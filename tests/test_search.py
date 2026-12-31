"""Tests for library-wide search and the standalone VLM page parser (mocked HTTP)."""

import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from ingest_library import init_library_db
from maktaba.page_parser import OcrConfigError, OcrRequestError, check_ocr_config, parse_image
from maktaba.search import LibrarySearch, backfill, index_book, status


class _FakeOcrHandler(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        type(self).requests.append((self.path, body, self.headers.get("Authorization")))
        payload = {"choices": [{"message": {"content": "  ```\nنماز کی اہمیت\n```  "}, "finish_reason": "stop"}],
                   "usage": {"total_tokens": 10}}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class LibrarySearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="search-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.db = str(self.tmp / "library.sqlite")
        self.con = init_library_db(Path(self.db))
        self.addCleanup(self.con.close)
        self.search = LibrarySearch(self.db)

    def store(self, lang, book_id, pages, title="", aligned=1, stamp="1"):
        """Write a book's text the way ingestion does, without indexing it."""
        self.con.execute("DELETE FROM library WHERE book_id=?", (book_id,))
        self.con.execute("DELETE FROM library_pages WHERE book_id=?", (book_id,))
        self.con.execute(
            "INSERT INTO library (lang, book_id, title, s3_prefix, original_key, original_size, original_sha256, text_key, "
            "text_chars, page_count, content_source, ingested_at, page_aligned) VALUES (?,?,?,'','',1,'','',?,?,'pdftotext',?,?)",
            (lang, book_id, title or book_id, sum(map(len, pages)), len(pages), stamp, aligned))
        self.con.executemany("INSERT INTO library_pages VALUES (?,?,?,?)",
                             [(lang, book_id, n, text) for n, text in enumerate(pages, 1)])
        self.con.commit()

    def add(self, *args, **kwargs):
        self.store(*args, **kwargs)
        return index_book(self.con, args[0], args[1])

    def found(self, query, **kwargs):
        return [(r["book_id"], r["page"]) for r in self.search.search_books(query, **kwargs)]

    def test_finds_the_page_across_spelling_variants(self):
        self.add("ur", "b1", ["", "وضو کا بیان", "كِتابُ الصلوٰة کی اہمیت"])
        self.add("ar", "b2", ["كتاب الزكاة"])
        self.assertEqual(self.found("کتاب", lang="ur"), [("b1", 3)])
        self.assertEqual({b for b, _ in self.found("کتاب")}, {"b1", "b2"})
        self.assertIn("⟦كِتابُ⟧", self.search.search_books("کتاب", lang="ur")[0]["snippet"])

    def test_hindi_words_that_differ_only_in_vowels_stay_apart(self):
        self.add("hi", "h", ["दिन का समय"])
        self.assertEqual((self.found("दिन"), self.found("दान")), ([("h", 1)], []))

    def test_each_book_is_listed_once(self):
        self.add("en", "b1", ["prayer and fasting"] * 5)
        self.add("en", "b2", ["prayer at night, a long page about many other things"])
        self.assertEqual(sorted(b for b, _ in self.found("prayer")), ["b1", "b2"])
        self.assertEqual(len(self.found("prayer", limit=1)), 1)

    def test_snippet_shows_where_the_words_meet(self):
        self.add("en", "b1", ["the other rite " * 30 + "zakat is due on gold. " + "together again " * 30])
        text = self.search.search_books("zakat on gold")[0]["snippet"]
        self.assertIn("⟦zakat⟧ is due ⟦on⟧ ⟦gold.⟧", text)
        self.assertLess(len(text), 250)
        self.assertNotIn("⟦the", self.search.search_books("on")[0]["snippet"])

    def test_title_match_has_no_page(self):
        self.add("en", "b1", ["nothing here"], title="Garden of the Righteous")
        self.assertEqual(self.found("righteous garden"), [("b1", None)])

    def test_unaligned_text_gives_no_page_number(self):
        self.add("en", "b1", ["prayer"], aligned=0)
        self.assertEqual(self.found("prayer"), [("b1", None)])

    def test_trailing_words_are_dropped_only_when_nothing_matches(self):
        self.add("en", "b1", ["the prayer of travellers"])
        self.assertEqual(self.found("prayer travellers zebra"), [("b1", 1)])
        self.assertEqual(self.found("prayer zebra giraffe"), [])

    def test_query_syntax_is_treated_as_text(self):
        self.add("en", "b1", ["prayer and near things"])
        for query in ('"prayer', "prayer AND NOT (", "body:prayer*", "NEAR(prayer things)", "؟", '"', ""):
            self.search.search_books(query)
        self.assertEqual(self.found('"prayer"', lang='en" OR body : "x'), [])
        self.assertEqual(self.found('prayer*'), [("b1", 1)])

    def test_reindexing_replaces_only_what_changed(self):
        self.assertEqual(self.add("en", "b1", ["alpha", "beta", "gamma"]), 4)  # three pages and the title
        self.assertEqual(self.add("en", "b1", ["alpha", "delta"]), 3)  # beta out, delta in, gamma out
        self.assertEqual((self.found("beta"), self.found("gamma"), self.found("delta")), ([], [], [("b1", 2)]))
        self.assertEqual(self.add("en", "b1", ["alpha", "delta"]), 0)

    def test_backfill_catches_up_with_the_library(self):
        self.add("en", "gone", ["old book"])
        self.add("en", "changed", ["first words"])
        self.store("en", "changed", ["second words"], stamp="2")
        self.store("en", "new", ["third words"])
        self.con.execute("DELETE FROM library WHERE book_id='gone'")
        self.con.commit()
        self.assertEqual(status(self.db), {"library_books": 2, "indexed_books": 0})
        self.assertEqual(backfill(self.db, progress=False), 3)
        self.assertEqual(status(self.db), {"library_books": 2, "indexed_books": 2})
        self.assertEqual(sorted(self.found("words")), [("changed", 1), ("new", 1)])
        self.assertEqual((self.found("first"), self.found("old")), ([], []))
        self.assertEqual(backfill(self.db, progress=False), 0)


class PageParserTests(unittest.TestCase):
    def setUp(self):
        _FakeOcrHandler.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOcrHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        self.tmp = Path(tempfile.mkdtemp(prefix="ocr-test-"))
        self.img = self.tmp / "page.jpg"
        self.img.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_parse_image_openai_compatible_request_shape(self):
        res = parse_image(self.img, model="test-vlm", backend="openai-compatible", base_url=self.base, max_attempts=1)
        self.assertEqual(res["text"], "نماز کی اہمیت")
        self.assertEqual(res["model"], "test-vlm")
        self.assertEqual(res["backend"], "openai-compatible")
        path, body, _ = _FakeOcrHandler.requests[0]
        self.assertTrue(path.endswith("/v1/chat/completions"))
        self.assertEqual(body["model"], "test-vlm")
        self.assertEqual(body["temperature"], 0)
        user = body["messages"][1]["content"]
        self.assertTrue(user[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        self.assertIn("Do not translate", body["messages"][0]["content"])

    def test_parse_image_rejects_empty_truncated_response_without_paid_retries(self):
        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({
                    "choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                    "usage": {"completion_tokens": 4096},
                }).encode("utf-8")

        with mock.patch("maktaba.page_parser.urllib.request.urlopen", return_value=_Resp()) as urlopen:
            with self.assertRaises(OcrRequestError):
                parse_image(self.img, model="test-vlm", backend="openai-compatible", base_url=self.base,
                            max_attempts=3, reasoning_effort="none")
        self.assertEqual(urlopen.call_count, 1)

    def test_parse_image_forwards_reasoning_effort(self):
        parse_image(self.img, model="test-vlm", backend="openai-compatible", base_url=self.base,
                    max_attempts=1, reasoning_effort="none")
        body = _FakeOcrHandler.requests[0][1]
        self.assertEqual(body["reasoning_effort"], "none")
        self.assertEqual(body["max_tokens"], 16384)

    def test_retry_request_payload_varies_to_break_cache_pinning(self):
        import json
        seen = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                finish = "length" if len(seen) == 1 else "stop"
                content = "" if finish == "length" else "clean page transcription"
                return json.dumps({"choices": [{"finish_reason": finish, "message": {"content": content}}]}).encode()

        def _open(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            seen.append(body["messages"][1]["content"][0]["text"])
            return _Resp()

        with mock.patch.dict(os.environ, {"MAKTABA_OCR_PROVIDER": "DeepInfra"}, clear=False), \
                mock.patch("urllib.request.urlopen", side_effect=_open):
            out = parse_image(self.img, model="test-model", backend="openrouter", max_attempts=2, retry_on_length=True)
        self.assertEqual(out["text"], "clean page transcription")
        self.assertEqual(len(seen), 2)
        self.assertNotEqual(seen[0], seen[1])
        self.assertIn("[retry 2-", seen[1])

    def test_missing_openrouter_key_is_reported(self):
        with mock.patch.dict(os.environ, {"MAKTABA_OCR_KEY_FILE": str(self.tmp / "missing.key"),
                                          "MAKTABA_OCR_BACKEND": "openrouter"}, clear=False):
            os.environ.pop("OPENROUTER_API_KEY", None)
            os.environ.pop("MAKTABA_OCR_API_KEY", None)
            with self.assertRaises(OcrConfigError):
                parse_image(self.img)
            cfg = check_ocr_config()
            self.assertFalse(cfg["ok"])
            self.assertIn("key", cfg["error"].lower())


if __name__ == "__main__":
    unittest.main()
