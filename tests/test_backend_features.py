"""Tests for the backend HTTP feature set (profile, daily, TTS, audio, feeds, plugins, MCP, PWA)."""

import os
import hashlib
import http.client
import json
import shutil
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

os.environ["MAKTABA_BUCKET"] = ""  # keep page rendering off the network
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import maktaba.tts as tts_mod  # noqa: E402
from app import server as server_mod  # noqa: E402
from app.server import create_server  # noqa: E402
from build_catalog import INDEXES, SCHEMA  # noqa: E402
from ingest_library import init_library_db  # noqa: E402
from maktaba.library import Library  # noqa: E402


class FakeSearch:
    def search_books(self, q, lang=None, limit=20):
        return []

    def search_book(self, lang, book_id, q, limit=50):
        return {"total": 0, "matches": []}


def write_catalog_fixture(db_path: Path) -> None:
    con = sqlite3.connect(str(db_path))
    con.executescript(SCHEMA)
    con.executescript(INDEXES)
    con.executemany(
        "INSERT INTO meta (key, value) VALUES (?, ?)",
        [
            ("updated", "2026-12-19"),
            ("built_at", "2026-12-19T00:00:00Z"),
            ("source_url", "https://example.org"),
            ("attribution", "Al-Maktaba al-Basiqa"),
        ],
    )
    con.executemany(
        "INSERT INTO languages (lang, label, sort_order, meta_json) VALUES (?, ?, ?, ?)",
        [
            ("ur", "اردو", 1, json.dumps({"label": "اردو", "group_count": 1})),
            ("ar", "العربية", 2, json.dumps({"label": "العربية", "group_count": 0})),
            ("en", "English", 3, json.dumps({"label": "English", "group_count": 1})),
            ("hi", "हिंदी", 4, json.dumps({"label": "हिंदी", "group_count": 0})),
        ],
    )
    books = [
        (
            "ur:namaz-ki-ahmiyat", "ur", "namaz-ki-ahmiyat", "نماز کی اہمیت",
            "امام احمد رضا خان", "fiqh", "ahlesunnat", 13, "namaz", 100, "2020",
            "archive", "namaz ki ahmiyat", "", "", "", "", "", "", "",
        ),
        (
            "en:en-book", "en", "en-book", "Prayer Book",
            "Author Y", "fiqh", "", 10, "prayer", 50, "2018",
            "archive", "prayer book", "", "", "", "", "", "", "",
        ),
    ]
    for row in books:
        cur = con.execute(
            "INSERT INTO books (uid, lang, book_id, title, author, fann, maslak, century, work_key, "
            "downloads, year, source, alt_title, source_label, channel_title, size, page, pdf, cover, reader) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )
        con.execute(
            "INSERT INTO books_fts (rowid, title, author, alt_title, source_label, book_id) VALUES (?, ?, ?, ?, ?, ?)",
            (cur.lastrowid, row[3], row[4], row[12], row[13], row[2]),
        )
    con.commit()
    con.close()


def write_library_fixture(lib_db: Path) -> None:
    con = init_library_db(lib_db)
    con.execute(
        "INSERT INTO library (lang, book_id, title, author, fann, maslak, century, s3_prefix, "
        "original_key, original_size, original_sha256, text_key, text_chars, page_count, "
        "content_source, source, source_page, source_pdf, ingested_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "ur", "namaz-ki-ahmiyat", "نماز کی اہمیت", "امام احمد رضا خان", "fiqh", "ahlesunnat", 13,
            "library/ur/fiqh/namaz-ki-ahmiyat", "library/ur/fiqh/namaz-ki-ahmiyat/book.pdf",
            12345, "sha", "library/ur/fiqh/namaz-ki-ahmiyat/content.txt", 64, 2,
            "pdftotext", "archive", "https://archive.org/details/namaz-ki-ahmiyat",
            "https://archive.org/download/namaz-ki-ahmiyat/book.pdf", "2026-12-21T00:00:00Z",
        ),
    )
    con.execute(
        "INSERT INTO library (lang, book_id, title, author, fann, maslak, century, s3_prefix, "
        "original_key, original_size, original_sha256, text_key, text_chars, page_count, "
        "content_source, source, source_page, source_pdf, ingested_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "ur", "archivefile:demo", "Recovered Book", "Recovered Author", "fiqh", "ahlesunnat", 13,
            "library/ur/fiqh/archivefile-demo", "library/ur/fiqh/archivefile-demo/book.pdf",
            100, "sha2", "library/ur/fiqh/archivefile-demo/content.txt", 20, 1,
            "ocr", "archivefile", "https://archive.org/details/archivefile-demo",
            "https://archive.org/download/archivefile-demo/book.pdf", "2026-12-21T01:00:00Z",
        ),
    )
    con.executemany(
        "INSERT INTO library_pages (lang, book_id, page_no, text) VALUES (?, ?, ?, ?)",
        [
            ("ur", "namaz-ki-ahmiyat", 1, "نماز کی اہمیت اور فضیلت"),
            ("ur", "namaz-ki-ahmiyat", 2, "اس صفحے میں نماز کے احکام ہیں"),
            ("ur", "archivefile:demo", 1, "بحالی شدہ کتاب کا متن"),
        ],
    )
    con.commit()
    con.close()


class HttpResponse:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body

    def header(self, name):
        lowered = name.lower()
        for key, value in self.headers:
            if key.lower() == lowered:
                return value
        return None

    def headers_all(self, name):
        lowered = name.lower()
        return [value for key, value in self.headers if key.lower() == lowered]

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class BackendFeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="maktaba-backend-"))
        cls.db_path = cls.tmp / "catalog.sqlite"
        write_catalog_fixture(cls.db_path)
        cls.library_db = cls.tmp / "library.sqlite"
        write_library_fixture(cls.library_db)
        cls.audio_dir = cls.tmp / "audio"
        cls.server = create_server(
            str(cls.db_path),
            host="127.0.0.1",
            port=0,
            quiet=True,
            library_db=str(cls.library_db),
            search_client=FakeSearch(),
            audio_dir=str(cls.audio_dir),
        )
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        hdrs = dict(headers or {})
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        try:
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            return HttpResponse(resp.status, resp.getheaders(), data)
        finally:
            conn.close()

    def get(self, path, headers=None):
        return self.request("GET", path, headers=headers)

    def test_existing_routes_preserved(self):
        health = self.get("/api/health")
        self.assertEqual(health.status, 200)
        self.assertEqual(health.json()["status"], "ok")
        stats = self.get("/api/stats").json()
        self.assertEqual(stats["total_books"], 2)
        self.assertEqual(stats["library_books"], 2)
        books = self.get("/api/books?lang=ur").json()
        self.assertEqual(books["total"], 1)
        self.assertTrue(books["books"][0]["readable"])
        reader = self.get("/api/reader?lang=ur&id=namaz-ki-ahmiyat&page=1")
        self.assertEqual(reader.status, 200)
        self.assertIn("نماز", reader.json()["text"])
        self.assertEqual(self.get("/api/reader?lang=ur&id=missing").status, 404)
        self.assertEqual(self.get("/api/books?lang=ur&sort=bogus").status, 400)
        robots = self.get("/robots.txt")
        self.assertEqual(robots.status, 200)
        self.assertIn("Disallow: /api/reader", robots.body.decode("utf-8"))
        self.assertIn("/feed/", robots.body.decode("utf-8"))
        llms = self.get("/llms.txt").body.decode("utf-8")
        self.assertIn("Al-Maktaba Catalog", llms)
        self.assertIn("/openapi.json", llms)
        self.assertIn("/mcp", llms)
        self.assertIn("/feed/", llms)

    def test_profile_cookie_get_post(self):
        default = self.get("/api/profile")
        self.assertEqual(default.status, 200)
        self.assertEqual(default.json(), {"gender": "male", "language": "ur"})

        res = self.request("POST", "/api/profile", {"gender": "female", "language": "ar"})
        self.assertEqual(res.status, 200)
        self.assertEqual(res.json(), {"gender": "female", "language": "ar"})
        set_cookies = res.headers_all("Set-Cookie")
        joined = "\n".join(set_cookies)
        self.assertIn("maktaba_gender=female; Path=/; SameSite=Lax; Max-Age=31536000", joined)
        self.assertIn("maktaba_lang=ar; Path=/; SameSite=Lax; Max-Age=31536000", joined)
        cookie = "; ".join(c.split(";", 1)[0] for c in set_cookies)
        with_cookie = self.get("/api/profile", headers={"Cookie": cookie})
        self.assertEqual(with_cookie.json(), {"gender": "female", "language": "ar"})

        # Partial update keeps the other value.
        res = self.request("POST", "/api/profile", {"gender": "male"}, headers={"Cookie": cookie})
        self.assertEqual(res.status, 200)
        self.assertEqual(res.json(), {"gender": "male", "language": "ar"})

        self.assertEqual(self.request("POST", "/api/profile", {"gender": "other"}).status, 400)
        self.assertEqual(self.request("POST", "/api/profile", {"language": "xx"}).status, 400)
        self.assertEqual(self.request("POST", "/api/profile", ["male"]).status, 400)
        self.assertEqual(self.request("POST", "/api/profile", b"not-json").status, 400)
        self.assertEqual(self.request("POST", "/api/profile", {"gender": 1}).status, 400)

    def test_daily_reading_and_effective_gender(self):
        res = self.get("/api/daily?lang=ur&gender=female")
        self.assertEqual(res.status, 200)
        data = res.json()
        self.assertEqual(data["lang"], "ur")
        self.assertEqual(data["gender"], "female")
        self.assertEqual(data["voice"], {"voice": "ur-PK-UzmaNeural", "gender": "female", "lang": "ur"})
        self.assertEqual(data["voice_name"], "ur-PK-UzmaNeural")
        self.assertEqual(data["feed_url"], "/feed/ur/female.xml")
        self.assertIsNone(data["audio_url"])
        self.assertIn(data["book"]["book_id"], ("namaz-ki-ahmiyat", "archivefile:demo"))
        self.assertIn(data["page"], (1, 2))
        self.assertTrue(data["text"])
        self.assertIn("attribution", data)
        self.assertIsNotNone(data["date"])

        # Profile cookie wins over the query parameter.
        male = self.get("/api/daily?lang=ur&gender=female", headers={"Cookie": "maktaba_gender=male; maktaba_lang=ur"})
        self.assertEqual(male.status, 200)
        mdata = male.json()
        self.assertEqual(mdata["gender"], "male")
        self.assertEqual(mdata["voice"]["voice"], "ur-PK-AsadNeural")
        self.assertEqual(mdata["feed_url"], "/feed/ur/male.xml")

        # Invalid query gender falls back to male when no cookie is present.
        fallback = self.get("/api/daily?lang=ur&gender=bogus").json()
        self.assertEqual(fallback["gender"], "male")

        # Once an episode file exists, audio_url points at it.
        date_str = mdata["date"]
        mp3 = self.audio_dir / "daily" / "ur" / "male" / f"{date_str}.mp3"
        mp3.parent.mkdir(parents=True, exist_ok=True)
        mp3.write_bytes(b"ID3DAILY")
        refreshed = self.get("/api/daily?lang=ur&gender=female", headers={"Cookie": "maktaba_gender=male"}).json()
        self.assertEqual(refreshed["audio_url"], f"/audio/daily/ur/male/{date_str}.mp3")

        # When an episode snapshot exists, the API serves the exact narrated excerpt
        # even if the library later changes.
        meta_path = mp3.with_suffix(".json")
        meta_path.write_text(
            json.dumps(
                {
                    "date": date_str,
                    "lang": "ur",
                    "gender": "male",
                    "title": "Snapshot Book",
                    "book": {"lang": "ur", "book_id": "snap-1", "title": "Snapshot Book", "author": "Author", "fann": "fiqh", "source": "archive"},
                    "text": "یہ اسنیپ شاٹ کا مسلسل متن ہے۔",
                    "page": 3,
                    "page_start": 3,
                    "page_end": 4,
                    "pages_read": 2,
                    "word_count": 5,
                    "attribution": "Snapshot Book — Author · Al-Maktaba Library",
                    "audio_url": f"/audio/daily/ur/male/{date_str}.mp3",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        snap = self.get("/api/daily?lang=ur&gender=male").json()
        self.assertEqual(snap["book"]["title"], "Snapshot Book")
        self.assertEqual(snap["text"], "یہ اسنیپ شاٹ کا مسلسل متن ہے۔")
        self.assertEqual(snap["page_end"], 4)
        self.assertEqual(snap["pages_read"], 2)
        self.assertEqual(snap["audio_url"], f"/audio/daily/ur/male/{date_str}.mp3")
        meta_path.unlink()

        self.assertEqual(self.get("/api/daily?lang=xx").status, 400)

    def test_tts_endpoint_gender_cache_and_errors(self):
        calls = []

        def fake_synthesize(text, lang, gender, out_path, rate="+0%"):
            path = Path(out_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            voice = tts_mod.resolve_voice(lang, gender)["voice"]
            data = ("MP3|" + voice + "|" + text).encode("utf-8")
            path.write_bytes(data)
            calls.append({"text": text, "lang": lang, "gender": gender, "out": str(out_path), "rate": rate})
            return {
                "path": str(out_path), "voice": voice, "gender": gender, "lang": lang,
                "chars": len(text), "bytes": len(data),
            }

        text = "نماز کی اہمیت"
        quoted = urllib.parse.urlencode({"lang": "ur", "gender": "female", "text": text})
        with mock.patch("maktaba.tts.synthesize", side_effect=fake_synthesize):
            res = self.get(
                "/api/tts?" + quoted,
                headers={"Cookie": "maktaba_gender=male; maktaba_lang=ur"},
            )
            self.assertEqual(res.status, 200)
            self.assertEqual(res.header("Content-Type"), "audio/mpeg")
            expected_voice = "ur-PK-AsadNeural"
            expected_bytes = ("MP3|" + expected_voice + "|" + text).encode("utf-8")
            self.assertEqual(res.body, expected_bytes)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["gender"], "male")
            self.assertEqual(calls[0]["lang"], "ur")
            self.assertEqual(calls[0]["text"], text)
            digest = hashlib.sha256((expected_voice + text).encode("utf-8")).hexdigest()
            cache_path = self.audio_dir / "cache" / f"{digest}.mp3"
            self.assertTrue(cache_path.is_file())
            self.assertEqual(cache_path.read_bytes(), expected_bytes)

            # Second request with the same effective voice/text hits the cache even if query asks female.
            res2 = self.get(
                "/api/tts?" + quoted,
                headers={"Cookie": "maktaba_gender=male"},
            )
            self.assertEqual(res2.status, 200)
            self.assertEqual(res2.body, expected_bytes)
            self.assertEqual(len(calls), 1)

            # No cookie -> query gender wins.
            res3 = self.get("/api/tts?" + quoted)
            self.assertEqual(res3.status, 200)
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1]["gender"], "female")
            self.assertEqual(calls[1]["lang"], "ur")
            self.assertEqual(tts_mod.resolve_voice("ur", "female")["voice"], "ur-PK-UzmaNeural")

            # Book page text resolution.
            page_q = urllib.parse.urlencode({"lang": "ur", "book_id": "namaz-ki-ahmiyat", "page": 2})
            res4 = self.get("/api/tts?" + page_q, headers={"Cookie": "maktaba_gender=female"})
            self.assertEqual(res4.status, 200)
            self.assertEqual(calls[-1]["text"], "اس صفحے میں نماز کے احکام ہیں")
            self.assertEqual(calls[-1]["gender"], "female")

        self.assertEqual(self.get("/api/tts?lang=ur").status, 400)
        self.assertEqual(self.get("/api/tts?lang=ur&text=" + "x" * 5001).status, 400)
        self.assertEqual(self.get("/api/tts?lang=xx&text=abc").status, 400)
        self.assertEqual(self.get("/api/tts?lang=ur&book_id=missing&page=1").status, 404)
        self.assertEqual(self.get("/api/tts?lang=ur&book_id=namaz-ki-ahmiyat&page=99").status, 400)

        with mock.patch("maktaba.tts.synthesize", side_effect=RuntimeError("boom")):
            failed = self.get("/api/tts?lang=en&text=hello")
            self.assertEqual(failed.status, 500)
            self.assertIn("error", failed.json())

    def test_audio_serving_range_head_and_traversal(self):
        rel = Path("daily") / "ur" / "male" / "2026-12-20.mp3"
        target = self.audio_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = b"ID3-0123456789ABCDEF"
        target.write_bytes(payload)
        url = "/audio/" + rel.as_posix()

        full = self.get(url)
        self.assertEqual(full.status, 200)
        self.assertEqual(full.header("Content-Type"), "audio/mpeg")
        self.assertEqual(full.header("Content-Length"), str(len(payload)))
        self.assertEqual(full.header("Accept-Ranges"), "bytes")
        self.assertEqual(full.body, payload)

        ranged = self.get(url, headers={"Range": "bytes=0-3"})
        self.assertEqual(ranged.status, 206)
        self.assertEqual(ranged.body, payload[:4])
        self.assertEqual(ranged.header("Content-Range"), f"bytes 0-3/{len(payload)}")
        self.assertEqual(ranged.header("Content-Length"), "4")

        suffix = self.get(url, headers={"Range": "bytes=-4"})
        self.assertEqual(suffix.status, 206)
        self.assertEqual(suffix.body, payload[-4:])

        bad_range = self.get(url, headers={"Range": "bytes=999-1000"})
        self.assertEqual(bad_range.status, 416)
        self.assertEqual(bad_range.header("Content-Range"), f"bytes */{len(payload)}")

        head = self.request("HEAD", url)
        self.assertEqual(head.status, 200)
        self.assertEqual(head.header("Content-Length"), str(len(payload)))
        self.assertEqual(head.body, b"")

        head_range = self.request("HEAD", url, headers={"Range": "bytes=2-5"})
        self.assertEqual(head_range.status, 206)
        self.assertEqual(head_range.header("Content-Length"), "4")
        self.assertEqual(head_range.body, b"")

        self.assertEqual(self.get("/audio/daily/ur/male/missing.mp3").status, 404)
        for bad in (
            "/audio/../catalog.sqlite",
            "/audio/%2e%2e/catalog.sqlite",
            "/audio/daily/../../catalog.sqlite",
            "/audio//etc/passwd",
            "/audio/daily\\..\\catalog.sqlite",
        ):
            res = self.get(bad)
            self.assertEqual(res.status, 404, bad)

    def test_podcast_episodes_and_rss(self):
        base = self.audio_dir / "daily" / "ur" / "male"
        base.mkdir(parents=True, exist_ok=True)
        episodes = []
        for day, size in (("2026-12-20", 30), ("2026-12-21", 40)):
            mp3 = base / f"{day}.mp3"
            mp3.write_bytes(b"A" * size)
            meta = {
                "date": day,
                "lang": "ur",
                "gender": "male",
                "voice": "ur-PK-AsadNeural",
                "title": f"Daily Reading {day}",
                "book_id": "namaz-ki-ahmiyat",
                "page": 1,
                "audio_file": str(mp3),
                "audio_url": f"/audio/daily/ur/male/{day}.mp3",
                "feed_url": "/feed/ur/male.xml",
                "chars": 100,
            }
            (base / f"{day}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
            episodes.append(meta)

        listing = self.get("/api/podcast/episodes?lang=ur&gender=female")
        self.assertEqual(listing.status, 200)
        ldata = listing.json()
        self.assertEqual(ldata["lang"], "ur")
        self.assertEqual(ldata["gender"], "female")
        self.assertEqual(ldata["episodes"], [])

        # Profile cookie overrides query gender.
        profile_list = self.get(
            "/api/podcast/episodes?lang=ur&gender=female",
            headers={"Cookie": "maktaba_gender=male"},
        )
        self.assertEqual(profile_list.status, 200)
        pdata = profile_list.json()
        self.assertEqual(pdata["gender"], "male")
        self.assertEqual([e["date"] for e in pdata["episodes"]], ["2026-12-21", "2026-12-20"])
        self.assertEqual(pdata["count"], 2)

        feed = self.get(
            "/feed/ur/male.xml",
            headers={"Host": "demo.trycloudflare.com"},
        )
        self.assertEqual(feed.status, 200)
        self.assertTrue(feed.header("Content-Type").startswith("application/rss+xml"))
        root = ET.fromstring(feed.body)
        self.assertEqual(root.tag, "rss")
        self.assertEqual(root.get("version"), "2.0")
        items = root.findall("./channel/item")
        self.assertEqual(len(items), 2)
        self.assertIn("2026-12-21", items[0].findtext("title"))
        enclosures = [item.find("enclosure") for item in items]
        self.assertEqual(
            [e.get("url") for e in enclosures],
            [
                "https://demo.trycloudflare.com/audio/daily/ur/male/2026-12-21.mp3",
                "https://demo.trycloudflare.com/audio/daily/ur/male/2026-12-20.mp3",
            ],
        )
        self.assertTrue(all(e.get("type") == "audio/mpeg" for e in enclosures))
        self.assertEqual([e.get("length") for e in enclosures], ["40", "30"])

        proxied = self.get(
            "/feed/ar/female.xml",
            headers={"Host": "maktaba.example", "X-Forwarded-Proto": "https"},
        )
        self.assertEqual(proxied.status, 200)
        proxied_root = ET.fromstring(proxied.body)
        link = proxied_root.findtext("./channel/link")
        self.assertEqual(link, "https://maktaba.example/feed/ar/female.xml")

        self.assertEqual(self.get("/feed/xx/male.xml").status, 404)
        self.assertEqual(self.get("/feed/ur/other.xml").status, 404)
        self.assertEqual(self.get("/feed/ur/male").status, 404)

    def test_notebook_export(self):
        md = self.get("/api/notebook/export?lang=ur")
        self.assertEqual(md.status, 200)
        self.assertTrue(md.header("Content-Type").startswith("text/markdown"))
        text = md.body.decode("utf-8")
        self.assertIn("نماز کی اہمیت", text)
        self.assertIn("امام احمد رضا خان", text)
        self.assertIn("### Page 1", text)
        self.assertIn("### Page 2", text)
        self.assertIn("اس صفحے میں نماز کے احکام ہیں", text)
        self.assertIn("Book ID: namaz-ki-ahmiyat", text)

        q = urllib.parse.quote("احکام")
        md_q = self.get(f"/api/notebook/export?lang=ur&q={q}")
        self.assertEqual(md_q.status, 200)
        qtext = md_q.body.decode("utf-8")
        self.assertIn("### Page 2", qtext)
        self.assertNotIn("### Page 1", qtext)

        js = self.get(f"/api/notebook/export?lang=ur&format=json&book_id=namaz-ki-ahmiyat")
        self.assertEqual(js.status, 200)
        self.assertTrue(js.header("Content-Type").startswith("application/json"))
        data = js.json()
        self.assertEqual(data["total_books"], 1)
        self.assertEqual(data["total_pages"], 2)
        book = data["books"][0]
        self.assertEqual(book["title"], "نماز کی اہمیت")
        self.assertEqual(book["author"], "امام احمد رضا خان")
        self.assertEqual([p["page"] for p in book["pages"]], [1, 2])
        self.assertIn("نماز", book["pages"][0]["text"])

        js_q = self.get(f"/api/notebook/export?lang=ur&format=json&q={q}").json()
        self.assertEqual(js_q["total_books"], 1)
        self.assertEqual([p["page"] for p in js_q["books"][0]["pages"]], [2])

        empty = self.get("/api/notebook/export?lang=ur&format=json&q=" + urllib.parse.quote("zzzznothing")).json()
        self.assertEqual(empty["total_books"], 0)
        self.assertEqual(empty["total_pages"], 0)

        # Filters work when lang is omitted (book_id lookup across languages).
        found = self.get("/api/notebook/export?format=json&book_id=namaz-ki-ahmiyat").json()
        self.assertEqual(found["books"][0]["lang"], "ur")
        self.assertEqual(self.get("/api/notebook/export?book_id=missing").status, 404)
        self.assertEqual(self.get("/api/notebook/export?format=pdf").status, 400)
        self.assertEqual(self.get("/api/notebook/export?lang=xx").status, 400)
        self.assertEqual(self.get("/api/notebook/export?limit=abc").status, 400)
        self.assertEqual(self.get("/api/notebook/export?limit=0").status, 400)

    def test_plugin_manifests_and_base_url(self):
        plugins_dir = self.tmp / "plugins"
        (plugins_dir / "chatgpt").mkdir(parents=True, exist_ok=True)
        (plugins_dir / "chatgpt" / "openapi.json").write_text(
            json.dumps({"openapi": "3.1.0", "servers": [{"url": "__BASE_URL__"}]}), encoding="utf-8"
        )
        (plugins_dir / "chatgpt" / "ai-plugin.json").write_text(
            json.dumps({"schema_version": "v1", "api": {"url": "__BASE_URL__/openapi.json"}}), encoding="utf-8"
        )
        (plugins_dir / "mcp.json").write_text(
            json.dumps({"name": "al-maktaba-catalog", "endpoint": "__BASE_URL__/mcp"}), encoding="utf-8"
        )
        with mock.patch.object(server_mod, "PLUGINS_DIR", plugins_dir):
            openapi = self.get("/openapi.json", headers={"Host": "abc.trycloudflare.com"})
            self.assertEqual(openapi.status, 200)
            self.assertTrue(openapi.header("Content-Type").startswith("application/json"))
            self.assertNotIn(b"__BASE_URL__", openapi.body)
            self.assertEqual(openapi.json()["servers"][0]["url"], "https://abc.trycloudflare.com")

            ai = self.get(
                "/.well-known/ai-plugin.json",
                headers={"Host": "al-maktaba.example", "X-Forwarded-Proto": "https"},
            )
            self.assertEqual(ai.status, 200)
            self.assertNotIn(b"__BASE_URL__", ai.body)
            self.assertEqual(ai.json()["api"]["url"], "https://al-maktaba.example/openapi.json")

            mcp_manifest = self.get("/.well-known/mcp.json", headers={"Host": "127.0.0.1:9999"})
            self.assertEqual(mcp_manifest.status, 200)
            self.assertEqual(mcp_manifest.json()["endpoint"], "http://127.0.0.1:9999/mcp")

    def test_pwa_static_routes(self):
        static_dir = self.tmp / "static"
        (static_dir / "icons").mkdir(parents=True, exist_ok=True)
        (static_dir / "index.html").write_text("<html>Al-Maktaba Catalog</html>", encoding="utf-8")
        manifest = {
            "name": "Al-Maktaba",
            "start_url": "/",
            "display": "standalone",
            "icons": [{"src": "/icons/icon.svg", "sizes": "any", "type": "image/svg+xml"}],
        }
        (static_dir / "manifest.webmanifest").write_text(json.dumps(manifest), encoding="utf-8")
        (static_dir / "sw.js").write_text("self.addEventListener('install', () => {});", encoding="utf-8")
        (static_dir / "offline.html").write_text("<html>Offline</html>", encoding="utf-8")
        (static_dir / "assistant.html").write_text("<html>Al-Maktaba Catalog</html>", encoding="utf-8")
        (static_dir / "icons" / "icon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")
        (static_dir / "rooticon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")
        with mock.patch.object(server_mod, "STATIC_DIR", static_dir):
            index = self.get("/")
            self.assertEqual(index.status, 200)
            self.assertIn("Al-Maktaba Catalog", index.body.decode("utf-8"))
            legacy = self.get("/static/rooticon.svg")
            self.assertEqual(legacy.status, 200)
            self.assertEqual(legacy.header("Content-Type"), "image/svg+xml")

            m = self.get("/manifest.webmanifest")
            self.assertEqual(m.status, 200)
            self.assertEqual(m.header("Content-Type"), "application/manifest+json")
            self.assertEqual(json.loads(m.body)["icons"][0]["src"], "/icons/icon.svg")

            sw = self.get("/sw.js")
            self.assertEqual(sw.status, 200)
            self.assertTrue(sw.header("Content-Type").startswith("application/javascript"))
            self.assertEqual(sw.header("Service-Worker-Allowed"), "/")
            self.assertIn(b"addEventListener", sw.body)

            off = self.get("/offline.html")
            self.assertEqual(off.status, 200)
            self.assertTrue(off.header("Content-Type").startswith("text/html"))
            self.assertIn(b"Offline", off.body)

            icon = self.get("/icons/icon.svg")
            self.assertEqual(icon.status, 200)
            self.assertEqual(icon.header("Content-Type"), "image/svg+xml")
            fallback_icon = self.get("/icons/rooticon.svg")
            self.assertEqual(fallback_icon.status, 200)

            self.assertEqual(self.get("/icons/../index.html").status, 404)
            self.assertEqual(self.get("/icons/%2e%2e/index.html").status, 404)
            self.assertEqual(self.get("/icons/missing.svg").status, 404)
            self.assertEqual(self.get("/manifest.webmanifest/extra").status, 404)

    def test_book_own_copy_and_library_only_fallback(self):
        own = self.get("/api/book?lang=ur&id=namaz-ki-ahmiyat")
        self.assertEqual(own.status, 200)
        own_data = own.json()
        self.assertTrue(own_data["readable"])
        self.assertTrue(own_data["own_copy"])
        self.assertEqual(own_data["page_count"], 2)
        self.assertEqual(own_data["content_source"], "pdftotext")
        self.assertNotIn("library_only", own_data)

        library_only = self.get("/api/book?lang=ur&id=" + urllib.parse.quote("archivefile:demo"))
        self.assertEqual(library_only.status, 200)
        data = library_only.json()
        self.assertEqual(data["lang"], "ur")
        self.assertEqual(data["book_id"], "archivefile:demo")
        self.assertEqual(data["title"], "Recovered Book")
        self.assertEqual(data["author"], "Recovered Author")
        self.assertEqual(data["fann"], "fiqh")
        self.assertEqual(data["maslak"], "ahlesunnat")
        self.assertEqual(data["century"], 13)
        self.assertEqual(data["source"], "archivefile")
        self.assertEqual(data["source_page"], "https://archive.org/details/archivefile-demo")
        self.assertEqual(data["source_pdf"], "https://archive.org/download/archivefile-demo/book.pdf")
        self.assertEqual(data["url"], data["source_page"])
        self.assertEqual(data["pdf"], data["source_pdf"])
        self.assertEqual(data["reader"], "")
        self.assertTrue(data["readable"])
        self.assertTrue(data["library_only"])
        self.assertEqual(data["copies"], [])
        self.assertEqual(data["page_count"], 1)
        self.assertEqual(data["content_source"], "ocr")

        # The reader works for library-only books too.
        reader = self.get("/api/reader?lang=ur&id=" + urllib.parse.quote("archivefile:demo") + "&page=1")
        self.assertEqual(reader.status, 200)
        self.assertIn("بحالی", reader.json()["text"])

        catalog_only = self.get("/api/book?lang=en&id=en-book")
        self.assertEqual(catalog_only.status, 200)
        catalog_data = catalog_only.json()
        self.assertFalse(catalog_data["readable"])
        self.assertNotIn("library_only", catalog_data)
        self.assertNotIn("own_copy", catalog_data)

        self.assertEqual(self.get("/api/book?lang=ur&id=missing").status, 404)

    def test_request_book_routes_removed(self):
        self.assertEqual(self.get("/api/request-book?lang=en&id=en-book").status, 404)
        self.assertEqual(
            self.request("POST", "/api/request-book", {"lang": "en", "book_id": "en-book"}).status,
            404,
        )

    def test_library_pagination_and_totals(self):
        # Direct Library.list_books LIMIT/OFFSET pagination.
        lib = Library(str(self.library_db))
        all_books = lib.list_books()
        self.assertEqual(len(all_books), 2)
        self.assertEqual([b["book_id"] for b in all_books], ["archivefile:demo", "namaz-ki-ahmiyat"])
        first = lib.list_books(limit=1, offset=0)
        second = lib.list_books(limit=1, offset=1)
        beyond = lib.list_books(limit=1, offset=2)
        self.assertEqual([b["book_id"] for b in first], ["archivefile:demo"])
        self.assertEqual([b["book_id"] for b in second], ["namaz-ki-ahmiyat"])
        self.assertEqual(beyond, [])
        self.assertEqual([b["book_id"] for b in lib.list_books("ur", 10, 1)], ["namaz-ki-ahmiyat"])
        self.assertEqual(lib.list_books("en"), [])
        with self.assertRaises(ValueError):
            lib.list_books(offset=-1)

        # HTTP /api/library defaults and pagination metadata.
        default = self.get("/api/library")
        self.assertEqual(default.status, 200)
        ddata = default.json()
        self.assertEqual(ddata["total"], 2)
        self.assertEqual(ddata["total_in_language"], 2)
        self.assertEqual(ddata["limit"], 100)
        self.assertEqual(ddata["offset"], 0)
        self.assertEqual([b["book_id"] for b in ddata["books"]], ["archivefile:demo", "namaz-ki-ahmiyat"])

        page = self.get("/api/library?lang=ur&limit=1&offset=1")
        self.assertEqual(page.status, 200)
        pdata = page.json()
        self.assertEqual(pdata["total"], 2)
        self.assertEqual(pdata["total_in_language"], 2)
        self.assertEqual(pdata["limit"], 1)
        self.assertEqual(pdata["offset"], 1)
        self.assertEqual([b["book_id"] for b in pdata["books"]], ["namaz-ki-ahmiyat"])

        beyond = self.get("/api/library?lang=ur&limit=5&offset=10").json()
        self.assertEqual(beyond["total"], 2)
        self.assertEqual(beyond["total_in_language"], 2)
        self.assertEqual(beyond["offset"], 10)
        self.assertEqual(beyond["books"], [])

        other_lang = self.get("/api/library?lang=en").json()
        self.assertEqual(other_lang["total"], 2)
        self.assertEqual(other_lang["total_in_language"], 0)
        self.assertEqual(other_lang["books"], [])

        capped = self.get("/api/library?limit=999").json()
        self.assertEqual(capped["limit"], 500)

        self.assertEqual(self.get("/api/library?limit=abc").status, 400)
        self.assertEqual(self.get("/api/library?offset=abc").status, 400)
        self.assertEqual(self.get("/api/library?offset=-1").status, 400)

    def test_mcp_discover_and_http_bridge(self):
        fake_pkg = types.ModuleType("mcp")
        fake_server = types.ModuleType("mcp.server")
        fake_server.TOOLS = [
            {"name": "search_books", "description": "Search catalog"},
            {"name": "get_daily_reading", "description": "Daily reading"},
            {"name": "list_podcast_episodes", "description": "Podcast episodes"},
        ]
        calls = []

        def fake_handle_rpc(payload, *, catalog, library=None, search=None):
            calls.append((payload, catalog, library, search))
            method = payload.get("method")
            if method == "notifications/initialized":
                return None
            if method == "initialize":
                return {
                    "jsonrpc": "2.0",
                    "id": payload.get("id"),
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "al-maktaba-catalog", "version": "0.1"},
                    },
                }
            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": payload.get("id"), "result": {"tools": fake_server.TOOLS}}
            return {
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "error": {"code": -32601, "message": f"method not found: {method}"},
            }

        fake_server.handle_rpc = fake_handle_rpc
        fake_pkg.server = fake_server

        with mock.patch.dict(sys.modules, {"mcp": fake_pkg, "mcp.server": fake_server}):
            discover = self.get(
                "/api/mcp/discover",
                headers={"Host": "abc.trycloudflare.com"},
            )
            self.assertEqual(discover.status, 200)
            d = discover.json()
            self.assertEqual(d["name"], "al-maktaba-catalog")
            self.assertEqual(d["endpoint"], "https://abc.trycloudflare.com/mcp")
            self.assertEqual(d["transport"], "streamable-http")
            self.assertEqual(d["tools"], ["search_books", "get_daily_reading", "list_podcast_episodes"])

            init = self.request(
                "POST",
                "/mcp",
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            )
            self.assertEqual(init.status, 200)
            self.assertEqual(init.json()["result"]["protocolVersion"], "2024-11-05")
            self.assertEqual(len(calls), 1)
            self.assertIs(calls[0][1], self.server.catalog)
            self.assertIs(calls[0][2], self.server.library)
            self.assertIs(calls[0][3], self.server.search)

            tools = self.request("POST", "/mcp", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            self.assertEqual(tools.status, 200)
            self.assertEqual(
                [t["name"] for t in tools.json()["result"]["tools"]],
                ["search_books", "get_daily_reading", "list_podcast_episodes"],
            )

            note = self.request("POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"})
            self.assertEqual(note.status, 202)
            self.assertEqual(note.body, b"")

            unknown = self.request("POST", "/mcp", {"jsonrpc": "2.0", "id": 3, "method": "unknown/method"})
            self.assertEqual(unknown.status, 200)
            self.assertEqual(unknown.json()["error"]["code"], -32601)

            batch = self.request(
                "POST",
                "/mcp",
                [
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                ],
            )
            self.assertEqual(batch.status, 200)
            self.assertEqual(len(batch.json()), 1)
            self.assertEqual(batch.json()[0]["id"], 4)

        # Invalid JSON is a JSON-RPC parse error.
        bad = self.request("POST", "/mcp", b"{not json")
        self.assertEqual(bad.status, 400)
        self.assertEqual(bad.json()["error"]["code"], -32700)


if __name__ == "__main__":
    unittest.main()
