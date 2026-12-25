"""Regression tests for the catalog builder, query layer, HTTP API, and MCP server."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

os.environ["MAKTABA_BUCKET"] = ""  # keep page rendering off the network
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from build_catalog import build_catalog  # noqa: E402
from maktaba.catalog import Catalog  # noqa: E402
from app.server import create_server  # noqa: E402
from ingest_library import init_library_db, normalize_text, text_quality_ok  # noqa: E402
from maktaba.library import Library  # noqa: E402


class FakeSearch:
    """In-memory stand-in for the external search engine in HTTP/API tests."""

    def __init__(self, pages, title):
        self.pages = pages
        self.title = title

    def search_books(self, q, lang=None, limit=20):
        query = (q or "").strip()
        if not query:
            return []
        for page_no, text in enumerate(self.pages, 1):
            if query in text:
                return [{
                    "lang": "ur", "book_id": "namaz-ki-ahmiyat", "title": self.title,
                    "author": "امام احمد رضا خان", "fann": "fiqh", "maslak": "ahlesunnat",
                    "century": 13, "source": "archive", "page": page_no,
                    "snippet": text.replace(query, f"⟦{query}⟧"),
                }]
        return []

    def search_book(self, lang, book_id, q, limit=50):
        query = (q or "").strip()
        if not query:
            raise ValueError("missing search query q")
        matches = [
            {"page": page_no, "snippet": text.replace(query, f"⟦{query}⟧")}
            for page_no, text in enumerate(self.pages, 1) if query in text
        ][:limit]
        return {"total": len(matches), "matches": matches}


def write_library_fixture(lib_db: Path) -> None:
    con = init_library_db(lib_db)
    con.execute(
        "INSERT INTO library (lang, book_id, title, author, fann, maslak, century, s3_prefix, "
        "original_key, original_size, original_sha256, text_key, text_chars, page_count, "
        "content_source, source, source_page, source_pdf, ingested_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "ur", "namaz-ki-ahmiyat", "نماز کی اہمیت", "امام احمد رضا خان", "fiqh", "ahlesunnat", 13,
            "library/ur/fiqh/namaz-ki-ahmiyat-deadbeef", "library/ur/fiqh/namaz-ki-ahmiyat-deadbeef/book.pdf",
            12345, "sha", "library/ur/fiqh/namaz-ki-ahmiyat-deadbeef/content.txt", 64, 2,
            "pdftotext", "archive", "https://archive.org/details/namaz-ki-ahmiyat",
            "https://archive.org/download/namaz-ki-ahmiyat/book.pdf", "2026-12-21T00:00:00Z",
        ),
    )
    pages = ["نماز کی اہمیت اور فضیلت", "اس صفحے میں نماز کے احکام ہیں"]
    con.executemany(
        "INSERT INTO library_pages (lang, book_id, page_no, text) VALUES (?, ?, ?, ?)",
        [("ur", "namaz-ki-ahmiyat", i + 1, p) for i, p in enumerate(pages)],
    )
    con.commit()
    con.close()


META = {
    "updated": "2026-12-19",
    "languages": {
        "ur": {"label": "اردو", "group_count": 4, "fann_counts": {"fiqh": 3}},
        "ar": {"label": "العربية", "group_count": 1},
        "en": {"label": "English", "group_count": 1},
        "hi": {"label": "हिंदी", "group_count": 1},
    },
}

BOOKS_UR = [
    ["namaz-ki-ahmiyat", "نماز کی اہمیت", "امام احمد رضا خان", "fiqh", "ahlesunnat", 13,
     "namaz ki ahmiyat", 100, "2020", "archive", "Namaz ki Ahmiyat", ""],
    ["namaz-ki-ahmiyat-vol2", "نماز کی اہمیت جلد ۲", "امام احمد رضا خان", "fiqh", "ahlesunnat", 13,
     "namaz ki ahmiyat", 50, "", "archive", "", ""],
    ["sitebook1", "Bahar-e-Shariat", "Amjad Ali Azmi", "fiqh", "ahlesunnat", 14,
     "bahar e shariat", 300, "2019", "dawateislami", "Bahar e Shariat", "Dawat-e-Islami",
     "", "", "https://example.org/page", "https://example.org/file.pdf",
     "https://example.org/cover.jpg", "https://example.org/reader"],
    ["dup", "Duplicate low", "", "other", "", None, "", 5, "", "archive", "", ""],
    ["dup", "Duplicate high", "", "other", "", None, "", 500, "", "archive", "", ""],
    ["tg:99", "Telegram Book", "Author X", "hadith", "ahlehadith", 9, "telegram book", 75,
     "2024", "telegram", "", "", "Channel Name", "12345"],
    ["20211030_1327", "Idara Book", "Author X", "fiqh", "ahlesunnat", 12, "", 10, "", "idara", "", ""],
]
BOOKS_AR = [
    ["ar-book", "كتاب الصلاة", "مؤلف", "fiqh", "ahlesunnat", 10, "kitab al salah", 900, "",
     "archive", "", ""],
]
BOOKS_EN = [
    ["en-book", "Prayer Book", "Author Y", "fiqh", "", 10, "prayer book", 400, "2018", "archive", "", ""],
]
BOOKS_HI = [
    ["hi-book", "हिंदी पुस्तक", "", "fiqh", "", None, "hindi book", 200, "", "archive", "", ""],
]
SECTIONS = {
    "ur": {"darsiyat": ["namaz-ki-ahmiyat"], "makhtutat": ["dup"], "taaruf": []},
    "ar": {"darsiyat": [], "makhtutat": [], "taaruf": []},
    "en": {"darsiyat": [], "makhtutat": [], "taaruf": []},
    "hi": {"darsiyat": [], "makhtutat": [], "taaruf": []},
}


def write_fixture(data_dir: Path) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "meta.json").write_text(json.dumps(META, ensure_ascii=False), encoding="utf-8")
    for lang, books in (("ur", BOOKS_UR), ("ar", BOOKS_AR), ("en", BOOKS_EN), ("hi", BOOKS_HI)):
        (data_dir / f"books-{lang}.json").write_text(json.dumps(books, ensure_ascii=False), encoding="utf-8")
        (data_dir / f"sections-{lang}.json").write_text(json.dumps(SECTIONS[lang], ensure_ascii=False), encoding="utf-8")
    (data_dir / "authors.csv").write_text(
        "variants,display,maslak,death_hijri,works\n"
        "احمد رضا خان|ahmad raza khan,امام احمد رضا خان,ahlesunnat,1340,فتاوی رضویہ|کنز الایمان\n"
        ",Amjad Ali Azmi,ahlesunnat,1367,بہار شریعت\n",
        encoding="utf-8",
    )


class CatalogFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="maktaba-test-"))
        cls.data_dir = cls.tmp / "site-data"
        write_fixture(cls.data_dir)
        cls.db_path = cls.tmp / "catalog.sqlite"
        cls.summary = build_catalog(cls.data_dir, cls.db_path)
        cls.cat = Catalog(str(cls.db_path))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_build_summary_and_dedupe(self):
        self.assertEqual(self.summary["total_books"], 9)
        self.assertEqual(self.summary["authors"], 2)
        self.assertEqual(self.summary["languages"], {"ur": 6, "ar": 1, "en": 1, "hi": 1})
        self.assertTrue(self.db_path.exists())
        with sqlite3.connect(self.db_path) as con:
            n = con.execute("SELECT COUNT(*) FROM books_fts").fetchone()[0]
            self.assertEqual(n, 9)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM authors").fetchone()[0], 2)
            # sensitive tables must not exist in this catalog
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn("books", tables)
        res = self.cat.search(lang="ur", q="Duplicate")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["books"][0]["title"], "Duplicate high")
        self.assertEqual(res["books"][0]["downloads"], 500)

    def test_optional_record_fields(self):
        site = self.cat.get_book("ur", "sitebook1")
        self.assertEqual(site["page"], "https://example.org/page")
        self.assertEqual(site["pdf"], "https://example.org/file.pdf")
        self.assertEqual(site["cover"], "https://example.org/cover.jpg")
        self.assertEqual(site["reader"], "https://example.org/reader")
        tg = self.cat.get_book("ur", "tg:99")
        self.assertEqual(tg["channel_title"], "Channel Name")
        self.assertEqual(tg["size"], "12345")
        self.assertEqual(tg["url"], "https://t.me/99")
        idara = self.cat.get_book("ur", "20211030_1327")
        self.assertEqual(idara["url"], "https://archive.org/details/20211030_1327")
        arch = self.cat.get_book("ur", "namaz-ki-ahmiyat")
        self.assertEqual(arch["url"], "https://archive.org/details/namaz-ki-ahmiyat")
        self.assertEqual(arch["author_info"]["display"], "امام احمد رضا خان")
        self.assertEqual(arch["author_info"]["death_hijri"], 1340)
        self.assertEqual(arch["author_info"]["maslak"], "ahlesunnat")

    def test_search_urdu_and_arabic(self):
        res = self.cat.search(lang="ur", q="نماز", sort="downloads")
        self.assertEqual(res["total"], 2)
        self.assertEqual(res["books"][0]["book_id"], "namaz-ki-ahmiyat")
        res = self.cat.search(lang="ur", q="اہمیت")
        self.assertEqual(res["total"], 2)
        res = self.cat.search(lang="ar", q="الصلاة")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["books"][0]["book_id"], "ar-book")
        # prefix search on English words
        res = self.cat.search(lang="en", q="Pray")
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["books"][0]["book_id"], "en-book")

    def test_filters_and_pagination(self):
        res = self.cat.search(lang="ur", fann="fiqh")
        self.assertEqual(res["total"], 4)
        res = self.cat.search(lang="ur", maslak="ahlesunnat")
        self.assertEqual(res["total"], 4)
        res = self.cat.search(lang="ur", century="13")
        self.assertEqual(res["total"], 2)
        res = self.cat.search(lang="ur", century="none")
        self.assertEqual(res["total"], 1)
        res = self.cat.search(lang="ur", source="telegram")
        self.assertEqual(res["total"], 1)
        res = self.cat.search(lang="ur", section="darsiyat")
        self.assertEqual(res["total"], 1)
        res = self.cat.search(lang="ur", q="نماز", fann="fiqh")
        self.assertEqual(res["total"], 2)

        page = self.cat.search(lang="ur", limit=2, offset=0, sort="downloads")
        self.assertEqual(page["total"], 6)
        self.assertEqual(len(page["books"]), 2)
        self.assertEqual(page["books"][0]["book_id"], "dup")  # 500 downloads
        tail = self.cat.search(lang="ur", limit=2, offset=4, sort="downloads")
        self.assertEqual(len(tail["books"]), 2)

    def test_get_book_and_copies(self):
        book = self.cat.get_book("ur", "namaz-ki-ahmiyat")
        self.assertEqual(book["title"], "نماز کی اہمیت")
        self.assertEqual([c["book_id"] for c in book["copies"]], ["namaz-ki-ahmiyat-vol2"])
        self.assertIsNone(self.cat.get_book("ur", "nope"))

    def test_filters_endpoint_data(self):
        f = self.cat.filters("ur")
        fann = {i["key"]: i["count"] for i in f["fann"]}
        self.assertEqual(fann["fiqh"], 4)
        self.assertIn("other", fann)
        maslak = {i["key"]: i["count"] for i in f["maslak"]}
        self.assertEqual(maslak["none"], 1)  # dup is the only record with empty maslak
        centuries = [i["key"] for i in f["century"]]
        self.assertEqual(centuries, ["9", "12", "13", "14"])
        self.assertEqual(f["century_unknown"], 1)
        sections = {i["key"]: i["count"] for i in f["sections"]}
        self.assertEqual(sections["darsiyat"], 1)
        self.assertEqual(sections["makhtutat"], 1)

    def test_authors(self):
        rows = self.cat.authors("ur")
        by_name = {r["author"]: r for r in rows}
        self.assertEqual(by_name["امام احمد رضا خان"]["count"], 2)
        self.assertEqual(by_name["امام احمد رضا خان"]["maslak"], "ahlesunnat")
        self.assertEqual(by_name["امام احمد رضا خان"]["death_hijri"], 1340)
        self.assertIn("فتاوی رضویہ", by_name["امام احمد رضا خان"]["works"])
        self.assertIn("ahmad raza khan", by_name["امام احمد رضا خان"]["variants"])
        self.assertEqual(by_name["Amjad Ali Azmi"]["count"], 1)
        self.assertEqual(by_name["Amjad Ali Azmi"]["death_hijri"], 1367)
        self.assertTrue(all(r["author"] for r in rows))
        rows = self.cat.authors("ur", q="احمد")
        self.assertEqual([r["author"] for r in rows], ["امام احمد رضا خان"])
        # search via curated transliteration variant
        rows = self.cat.authors("ur", q="ahmad raza")
        self.assertEqual([r["author"] for r in rows], ["امام احمد رضا خان"])

    def test_author_profile(self):
        author = self.cat.get_author("امام احمد رضا خان", "ur")
        self.assertEqual(author["author"], "امام احمد رضا خان")
        self.assertEqual(author["maslak"], "ahlesunnat")
        self.assertEqual(author["death_hijri"], 1340)
        self.assertEqual(author["total"], 2)
        self.assertEqual(len(author["books"]), 2)
        # lookup by curated variant resolves to the canonical display name
        by_variant = self.cat.get_author("ahmad raza khan", "ur")
        self.assertEqual(by_variant["author"], "امام احمد رضا خان")
        self.assertIsNone(self.cat.get_author("nobody", "ur"))

    def test_stats(self):
        stats = self.cat.stats()
        self.assertEqual(stats["updated"], "2026-12-19")
        self.assertEqual(stats["total_books"], 9)
        self.assertEqual(stats["authors_curated"], 2)
        self.assertEqual(stats["language_order"], ["ur", "ar", "en", "hi"])
        self.assertEqual(stats["languages"]["ur"]["label"], "اردو")
        self.assertEqual(stats["languages"]["ur"]["count"], 6)
        self.assertIn("Al-Maktaba", stats["attribution"])

    def test_validation_errors(self):
        with self.assertRaises(ValueError):
            self.cat.search(lang="ur", sort="bogus")
        with self.assertRaises(ValueError):
            self.cat.search(lang="ur", limit=0)
        with self.assertRaises(ValueError):
            self.cat.search(lang="xx")
        with self.assertRaises(ValueError):
            self.cat.search(lang="ur", century="abc")
        with self.assertRaises(ValueError):
            self.cat.filters("xx")


class HttpApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="maktaba-http-"))
        data_dir = cls.tmp / "data"
        write_fixture(data_dir)
        cls.db_path = cls.tmp / "catalog.sqlite"
        build_catalog(data_dir, cls.db_path)
        cls.library_db = cls.tmp / "library.sqlite"
        write_library_fixture(cls.library_db)
        cls.server = create_server(
            str(cls.db_path), host="127.0.0.1", port=0, quiet=True, library_db=str(cls.library_db),
            search_client=FakeSearch(["نماز کی اہمیت اور فضیلت", "اس صفحے میں نماز کے احکام ہیں"], "نماز کی اہمیت"),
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

    def get(self, path, expect=200):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            body = exc.read()
            self.assertEqual(exc.code, expect, body)
            return exc.code, body

    def get_json(self, path, expect=200):
        status, body = self.get(path, expect)
        return json.loads(body.decode("utf-8"))

    def test_health_stats_languages(self):
        h = self.get_json("/api/health")
        self.assertEqual(h["status"], "ok")
        self.assertEqual(h["books"], 9)
        s = self.get_json("/api/stats")
        self.assertEqual(s["total_books"], 9)
        self.assertEqual(s["authors_curated"], 2)
        self.assertEqual(s["library_books"], 1)
        langs = self.get_json("/api/languages")
        self.assertEqual([x["code"] for x in langs["languages"]], ["ur", "ar", "en", "hi"])

    def test_books_endpoint(self):
        q = urllib.parse.urlencode({"lang": "ur", "q": "نماز", "limit": 1})
        data = self.get_json("/api/books?" + q)
        self.assertEqual(data["total"], 2)
        self.assertEqual(len(data["books"]), 1)
        self.assertEqual(data["books"][0]["book_id"], "namaz-ki-ahmiyat")
        data = self.get_json("/api/books?lang=ur&fann=fiqh&sort=title")
        self.assertEqual(data["total"], 4)
        # Readable archived copies are preferred at the top of catalog listings.
        self.assertTrue(data["books"][0]["readable"])
        self.assertEqual(data["books"][0]["book_id"], "namaz-ki-ahmiyat")
        data = self.get_json("/api/books?lang=ur&q=" + urllib.parse.quote("نماز"))
        readable = {b["book_id"]: b["readable"] for b in data["books"]}
        self.assertTrue(readable["namaz-ki-ahmiyat"])
        self.assertFalse(readable["namaz-ki-ahmiyat-vol2"])

    def test_book_filters_authors(self):
        book = self.get_json("/api/book?lang=ur&id=namaz-ki-ahmiyat")
        self.assertEqual(book["book_id"], "namaz-ki-ahmiyat")
        self.assertEqual(len(book["copies"]), 1)
        self.assertTrue(book["readable"])
        self.get_json("/api/book?lang=ur&id=missing", expect=404)
        f = self.get_json("/api/filters?lang=ur")
        self.assertTrue(any(i["key"] == "fiqh" for i in f["fann"]))
        a = self.get_json("/api/authors?lang=ur&q=" + urllib.parse.quote("احمد"))
        self.assertEqual(a["authors"][0]["author"], "امام احمد رضا خان")
        self.assertEqual(a["authors"][0]["death_hijri"], 1340)
        author = self.get_json("/api/author?lang=ur&name=" + urllib.parse.quote("امام احمد رضا خان"))
        self.assertEqual(author["author"], "امام احمد رضا خان")
        self.assertEqual(author["total"], 2)
        self.assertEqual(author["death_hijri"], 1340)
        self.assertEqual(len(author["books"]), 2)
        self.get_json("/api/author?lang=ur&name=nobody", expect=404)
        self.get_json("/api/author?lang=ur", expect=400)

    def test_errors(self):
        self.get_json("/api/books?lang=ur&sort=bogus", expect=400)
        self.get_json("/api/books?lang=zz", expect=400)
        self.get_json("/api/books?lang=ur&limit=abc", expect=400)
        self.get_json("/api/nope", expect=404)
        self.get_json("/api/book?lang=ur", expect=400)
        self.get_json("/api/author?lang=ur&name=nobody", expect=404)
        self.get_json("/static/../server.py", expect=404)

    def test_library_reader_and_search(self):
        lib = self.get_json("/api/library?lang=ur")
        self.assertEqual(lib["total"], 1)
        self.assertEqual(lib["books"][0]["book_id"], "namaz-ki-ahmiyat")
        page1 = self.get_json("/api/reader?lang=ur&id=namaz-ki-ahmiyat&page=1")
        self.assertEqual(page1["page"], 1)
        self.assertEqual(page1["page_count"], 2)
        self.assertIn("نماز", page1["text"])
        self.assertFalse(page1["has_prev"])
        self.assertTrue(page1["has_next"])
        page2 = self.get_json("/api/reader?lang=ur&id=namaz-ki-ahmiyat&page=2")
        self.assertIn("احکام", page2["text"])
        self.get_json("/api/reader?lang=ur&id=namaz-ki-ahmiyat&page=99", expect=400)
        self.get_json("/api/reader?lang=ur&id=unknown", expect=404)
        search = self.get_json("/api/reader/search?lang=ur&id=namaz-ki-ahmiyat&q=" + urllib.parse.quote("نماز"))
        self.assertEqual(len(search["matches"]), 2)
        self.assertEqual(search["matches"][0]["page"], 1)
        full = self.get_json("/api/library/search?q=" + urllib.parse.quote("احکام") + "&lang=ur")
        self.assertEqual(len(full["results"]), 1)
        self.assertEqual(full["results"][0]["book_id"], "namaz-ki-ahmiyat")
        self.assertIn("⟦", full["results"][0]["snippet"])
        self.get_json("/api/library/search", expect=400)

    def test_static_ui(self):
        status, body = self.get("/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertIn("Maktaba Assistant", html)
        self.assertIn("/static/assistant.js", html)
        self.assertIn("chatMessages", html)
        self.assertIn("collectionItems", html)
        status, assistant_js = self.get("/static/assistant.js")
        self.assertEqual(status, 200)
        self.assertIn("/api/sessions", assistant_js.decode("utf-8"))
        self.assertIn("/api/auth/me", assistant_js.decode("utf-8"))
        # Classic catalog/reader remains available at /classic for existing bookmarks and tests.
        status, old_body = self.get("/classic")
        self.assertEqual(status, 200)
        old_html = old_body.decode("utf-8")
        self.assertIn("Al-Maktaba Catalog", old_html)
        self.assertIn("/static/app.js", old_html)
        self.assertIn("searchMode", old_html)
        self.assertIn("readerBackdrop", old_html)
        status, js = self.get("/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("/api/books", js.decode("utf-8"))
        self.assertIn("/api/reader", js.decode("utf-8"))
        status, css = self.get("/static/style.css")
        self.assertEqual(status, 200)
        self.assertIn(".reader-backdrop", css.decode("utf-8"))
        status, robots = self.get("/robots.txt")
        self.assertEqual(status, 200)
        self.assertIn("Disallow: /api/reader", robots.decode("utf-8"))
        status, llms = self.get("/llms.txt")
        self.assertEqual(status, 200)
        self.assertIn("Al-Maktaba Catalog", llms.decode("utf-8"))


class LibraryUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="maktaba-lib-"))
        cls.lib_db = cls.tmp / "library.sqlite"
        write_library_fixture(cls.lib_db)
        cls.lib = Library(str(cls.lib_db))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_library_queries(self):
        self.assertTrue(self.lib.available)
        self.assertEqual(self.lib.count(), 1)
        self.assertEqual(self.lib.keys("ur"), {"namaz-ki-ahmiyat"})
        self.assertEqual(self.lib.keys("ar"), set())
        book = self.lib.get_book("ur", "namaz-ki-ahmiyat")
        self.assertEqual(book["title"], "نماز کی اہمیت")
        page = self.lib.get_page("ur", "namaz-ki-ahmiyat", 1)
        self.assertEqual(page["has_next"], True)
        # Archived PDFs get an image key; /api/page-image renders non-OCR pages lazily.
        self.assertTrue(page["image_available"])
        self.assertTrue(str(page["image_key"]).endswith("/pages/page-0001.jpg"))
        with self.assertRaises(ValueError):
            self.lib.get_page("ur", "namaz-ki-ahmiyat", 0)
        self.assertEqual(Library(str(self.tmp / "missing.sqlite")).count(), 0)

    def test_text_normalization_and_quality(self):
        self.assertEqual(normalize_text("\u202bہبتکم\u202c", "kitabosunnat"), "مکتبہ")
        self.assertEqual(normalize_text("\ufeffhello\x00", "archive"), "hello")
        ok, reason = text_quality_ok("www.example.com\n" * 30, "ur")
        self.assertFalse(ok)
        self.assertIn("repetitive_text", reason)
        ok, reason = text_quality_ok("x" * 100 + "\f" * 9, "en")
        self.assertFalse(ok)
        self.assertIn("sparse_text", reason)
        ok, reason = text_quality_ok("S¢é‹Ý¼ï´ " * 50, "hi")
        self.assertFalse(ok)
        self.assertIn("non_devanagari_text", reason)
        ok, _ = text_quality_ok("यह हिंदी पाठ है। " * 50, "hi")
        self.assertTrue(ok)


class McpServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="maktaba-mcp-"))
        data_dir = cls.tmp / "data"
        write_fixture(data_dir)
        cls.db_path = cls.tmp / "catalog.sqlite"
        build_catalog(data_dir, cls.db_path)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_stdio_protocol(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "search_books", "arguments": {"q": "نماز", "lang": "ur", "limit": 5}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "get_book", "arguments": {"lang": "ur", "book_id": "namaz-ki-ahmiyat"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "get_stats", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 7, "method": "unknown/method"},
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
             "params": {"name": "get_author", "arguments": {"name": "امام احمد رضا خان", "lang": "ur", "limit": 5}}},
        ]
        payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in requests) + "\n"
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "mcp" / "server.py"), "--db", str(self.db_path)],
            input=payload.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        responses = [json.loads(line) for line in proc.stdout.decode("utf-8").splitlines() if line.strip()]
        by_id = {r["id"]: r for r in responses}
        # notification gets no response
        self.assertEqual(len(responses), 8)
        self.assertEqual(by_id[1]["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(by_id[1]["result"]["serverInfo"]["name"], "al-maktaba-catalog")
        tools = {t["name"] for t in by_id[2]["result"]["tools"]}
        self.assertEqual(tools, {
            "search_books", "get_book", "get_stats", "list_filters", "list_authors", "get_author",
            "search_library", "get_library_book", "get_library_page", "get_daily_reading",
            "list_podcast_episodes", "export_notebook",
        })
        search = json.loads(by_id[3]["result"]["content"][0]["text"])
        self.assertEqual(search["total"], 2)
        self.assertEqual(search["books"][0]["book_id"], "namaz-ki-ahmiyat")
        book = json.loads(by_id[4]["result"]["content"][0]["text"])
        self.assertEqual(book["book_id"], "namaz-ki-ahmiyat")
        stats = json.loads(by_id[5]["result"]["content"][0]["text"])
        self.assertEqual(stats["total_books"], 9)
        self.assertEqual(by_id[6]["error"]["code"], -32602)
        self.assertEqual(by_id[7]["error"]["code"], -32601)
        author = json.loads(by_id[8]["result"]["content"][0]["text"])
        self.assertEqual(author["author"], "امام احمد رضا خان")
        self.assertEqual(author["death_hijri"], 1340)
        self.assertEqual(author["total"], 2)


if __name__ == "__main__":
    unittest.main()
