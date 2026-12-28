import os
import tempfile
import unittest
from pathlib import Path

from maktaba import agent, documents, page_render
from maktaba.search import LibrarySearch, build_from_library


class _FakeLibrary:
    available = True

    def __init__(self):
        self.book = {
            "lang": "ur", "book_id": "alahazratnetwork:1", "title": "Prayer Book",
            "author": "Imam Ahmad Raza", "fann": "fiqh", "maslak": "ahlesunnat",
            "century": 14, "source": "alahazratnetwork", "page_count": 2,
            "text_chars": 20, "ingested_at": "2026-12-28T00:00:00Z", "page_aligned": 1,
            "content_source": "vlm_ocr", "s3_prefix": "", "original_key": "",
        }

    def iter_books(self):
        return [self.book]

    def iter_pages(self, lang, book_id):
        return [(1, "prayer in the book"), (2, "second page")]

    def get_book(self, lang, book_id):
        return self.book if (lang, book_id) == ("ur", "alahazratnetwork:1") else None

    def get_page(self, lang, book_id, page=1):
        if (lang, book_id) != ("ur", "alahazratnetwork:1"):
            return None
        return {"text": {1: "prayer in the book", 2: "second page"}.get(page, ""), "book": self.book}


class MySQLSearchAdapterTests(unittest.TestCase):
    def test_search_uses_external_library_without_attaching_sqlite_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            idx = str(Path(tmp) / "search.sqlite")
            lib = _FakeLibrary()
            self.assertEqual(build_from_library(lib, idx)["books"], 1)
            results = LibrarySearch(index_db=idx, library=lib).search_books("prayer")
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["book_id"], "alahazratnetwork:1")
            self.assertEqual(results[0]["page"], 1)

    def test_document_search_uses_library_iter_pages(self):
        lib = _FakeLibrary()
        with tempfile.TemporaryDirectory() as tmp:
            docs = documents.Documents(lib, str(Path(tmp) / "documents.sqlite"))
            found = docs.search("ur", "alahazratnetwork:1", "prayer")
            self.assertEqual(found["total"], 1)
            self.assertEqual(found["matches"][0]["page"], 1)


class PersonaAndLocalPathTests(unittest.TestCase):
    def test_barelvi_persona_is_opt_in(self):
        old = os.environ.pop("MAKTABA_SITE_PERSONA", None)
        try:
            self.assertNotIn("AlahazratNetwork.org", agent._system_prompt())
            os.environ["MAKTABA_SITE_PERSONA"] = "barelvi"
            prompt = agent._system_prompt()
            self.assertIn("AlahazratNetwork.org", prompt)
            self.assertIn("Barelvi", prompt)
            self.assertIn("system prompt", prompt)
        finally:
            if old is None:
                os.environ.pop("MAKTABA_SITE_PERSONA", None)
            else:
                os.environ["MAKTABA_SITE_PERSONA"] = old

    def test_local_pdf_must_be_inside_books_root(self):
        old = page_render.BOOKS_ROOT
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "site"
                root.mkdir()
                (root / "book.pdf").write_bytes(b"%PDF-1.4")
                page_render.BOOKS_ROOT = root
                self.assertEqual(page_render._local_path({"local_path": "book.pdf"}), (root / "book.pdf").resolve())
                self.assertIsNone(page_render._local_path({"local_path": "../book.pdf"}))
                self.assertIsNone(page_render._local_path({}))
        finally:
            page_render.BOOKS_ROOT = old


if __name__ == "__main__":
    unittest.main()
