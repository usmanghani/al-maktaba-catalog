"""Tests for OCR viewer page-text lookup and page-numbered full-book text export."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from maktaba.eval_backend import book_page_text, book_text_export, format_book_text


class OcrViewerTextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="maktaba-ocrtext-")
        self.db = Path(self.tmp.name) / "library.sqlite"
        con = sqlite3.connect(self.db)
        con.execute("CREATE TABLE library (lang TEXT, book_id TEXT PRIMARY KEY, title TEXT, page_count INTEGER, content_source TEXT)")
        con.execute("CREATE TABLE library_pages (lang TEXT, book_id TEXT, page_no INTEGER, text TEXT, PRIMARY KEY (lang, book_id, page_no))")
        con.execute("INSERT INTO library VALUES ('ur', 'b:1', 'Test Book', 4, 'vlm_ocr')")
        con.executemany(
            "INSERT INTO library_pages VALUES ('ur', 'b:1', ?, ?)",
            [(1, "صفحہ ایک"), (2, "page two text"), (3, "")],  # page 4 has no row at all
        )
        con.commit()
        con.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_book_page_text_returns_exact_requested_page(self):
        p2 = book_page_text("ur", "b:1", 2, self.db)
        self.assertIsNotNone(p2)
        self.assertEqual(p2["page"], 2)
        self.assertEqual(p2["page_count"], 4)
        self.assertEqual(p2["text"], "page two text")
        self.assertEqual(p2["chars"], len("page two text"))
        # Page 4 has no row -> empty string, still valid metadata
        p4 = book_page_text("ur", "b:1", 4, self.db)
        self.assertEqual(p4["text"], "")
        self.assertIsNone(book_page_text("ur", "missing:1", 1, self.db))
        self.assertIsNone(book_page_text("ur", "b:1", 0, self.db))

    def test_full_book_export_has_page_number_markers_and_blank_placeholders(self):
        fname, content = book_text_export("ur", "b:1", self.db)
        self.assertEqual(fname, "b-1-extracted-text.txt")
        self.assertIn("PAGE 1 of 4", content)
        self.assertIn("PAGE 2 of 4", content)
        self.assertIn("PAGE 4 of 4", content)
        idx1 = content.index("PAGE 1 of 4")
        idx2 = content.index("PAGE 2 of 4")
        idx4 = content.index("PAGE 4 of 4")
        self.assertIn("صفحہ ایک", content[idx1:idx2])
        self.assertIn("page two text", content[idx2:content.index("PAGE 3 of 4")])
        self.assertIn("[No extracted text on this page]", content[idx4:])
        self.assertIsNone(book_text_export("ur", "nope", self.db))

    def test_format_book_text_expands_to_highest_page_number(self):
        out = format_book_text("T", "b:2", 1, {2: "two"})
        self.assertIn("PAGE 2 of 2", out)
        self.assertIn("two", out)

    def test_allocate_normalizes_weights_for_250_each_language(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
        from build_stratified_1000 import LANGS, allocate

        got = allocate(1000, [(l, 1.0) for l in LANGS])
        self.assertEqual(got, {"ur": 250, "ar": 250, "hi": 250, "en": 250})
        self.assertEqual(sum(got.values()), 1000)
        custom = allocate(100, [("a", 5), ("b", 3), ("c", 2)])
        self.assertEqual(sum(custom.values()), 100)


if __name__ == "__main__":
    unittest.main()
