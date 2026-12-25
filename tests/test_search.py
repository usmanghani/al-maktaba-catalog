"""Tests for external search client and standalone VLM page parser (mocked HTTP)."""

import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from maktaba.page_parser import OcrConfigError, check_ocr_config, parse_image
from maktaba.search import MeilisearchClient


class _FakeMeiliHandler(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, fmt, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        type(self).requests.append((self.path, body, self.headers.get("Authorization")))
        if self.path.endswith("/search"):
            hits = [
                {"lang": "ur", "book_id": "b1", "title": "Book One", "author": "A", "fann": "fiqh",
                 "maslak": "x", "century": 13, "source": "archive", "page": 1,
                 "_formatted": {"text": "⟦نماز⟧ کی اہمیت"}},
                {"lang": "ur", "book_id": "b1", "title": "Book One", "author": "A", "fann": "fiqh",
                 "maslak": "x", "century": 13, "source": "archive", "page": 2,
                 "_formatted": {"text": "دوسرا ⟦نماز⟧"}},
                {"lang": "ar", "book_id": "b2", "title": "Book Two", "author": "B", "fann": "quran",
                 "maslak": "y", "century": 10, "source": "archive", "page": 1,
                 "_formatted": {"text": "⟦نماز⟧"}},
            ]
            payload = {"hits": hits, "estimatedTotalHits": 3}
        else:
            payload = {"taskUid": 1}
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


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


class ExternalSearchTests(unittest.TestCase):
    def setUp(self):
        _FakeMeiliHandler.requests = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeMeiliHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.client = MeilisearchClient(url=self.url, api_key="test-key", index="maktaba_pages")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def test_search_books_groups_pages_and_passes_filter(self):
        results = self.client.search_books("نماز", lang="ur", limit=10)
        self.assertEqual([r["book_id"] for r in results], ["b1", "b2"])
        self.assertIn("⟦", results[0]["snippet"])
        path, body, auth = _FakeMeiliHandler.requests[0]
        self.assertEqual(path, "/indexes/maktaba_pages/search")
        self.assertEqual(auth, "Bearer test-key")
        self.assertEqual(body["filter"], 'lang = "ur"')
        self.assertEqual(body["attributesToCrop"], ["text"])
        self.assertEqual(body["highlightPreTag"], "⟦")

    def test_page_numbers_are_only_given_for_aligned_text(self):
        hits = [{"lang": "ur", "book_id": "old", "page": 7, "content_source": "archive_djvu"},
                {"lang": "ur", "book_id": "new", "page": 7, "content_source": "archive_djvu", "page_aligned": True},
                {"lang": "ur", "book_id": "ocr", "page": 7, "content_source": "vlm_ocr"}]
        with mock.patch.object(self.client, "_request", return_value={"hits": hits}):
            pages = {r["book_id"]: r["page"] for r in self.client.search_books("x")}
        self.assertEqual(pages, {"old": None, "new": 7, "ocr": 7})

    def test_pages_past_the_end_are_removed(self):
        self.client.delete_pages_after("ur", "b1", 0)  # The fake index reports page 1 as the last.
        path, body, _ = _FakeMeiliHandler.requests[-1]
        self.assertEqual((path, len(body)), ("/indexes/maktaba_pages/documents/delete-batch", 1))
        self.client.delete_pages_after("ur", "b1", 1)
        self.assertTrue(_FakeMeiliHandler.requests[-1][0].endswith("/search"))

    def test_search_book_filter_sort_and_limit(self):
        data = self.client.search_book("ur", 'b"1', "نماز", limit=2)
        self.assertEqual(data["total"], 2)
        self.assertEqual([m["page"] for m in data["matches"]], [1, 2])
        _, body, _ = _FakeMeiliHandler.requests[0]
        self.assertEqual(body["filter"], 'lang = "ur" AND book_id = "b\\"1"')
        self.assertEqual(body["sort"], ["page:asc"])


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
        import shutil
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
