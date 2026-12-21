"""Tests for text cleaning, language-script quality, and audiobook excerpts."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ingest_library import init_library_db
from maktaba import podcast, text
from maktaba.library import Library


def make_library(root: Path, books, pages, name="library.sqlite") -> Library:
    db_path = root / name
    con = init_library_db(db_path)
    try:
        for book in books:
            row = {
                "lang": book.get("lang", "ur"),
                "book_id": book["book_id"],
                "title": book.get("title", "Untitled"),
                "author": book.get("author", ""),
                "fann": book.get("fann", ""),
                "maslak": "",
                "century": None,
                "s3_prefix": f"s3/{book['book_id']}",
                "original_key": f"{book['book_id']}.pdf",
                "original_size": 1,
                "original_sha256": "0" * 64,
                "text_key": f"{book['book_id']}.txt",
                "text_chars": book.get("text_chars", 1200),
                "page_count": book.get("page_count", len(pages)),
                "content_source": book.get("content_source", "vlm_ocr"),
                "source": book.get("source", "archive"),
                "source_page": "",
                "source_pdf": "",
                "ingested_at": book.get("ingested_at", "2026-01-01T00:00:00Z"),
            }
            con.execute(
                "INSERT INTO library (lang, book_id, title, author, fann, maslak, century, s3_prefix, "
                "original_key, original_size, original_sha256, text_key, text_chars, page_count, "
                "content_source, source, source_page, source_pdf, ingested_at) "
                "VALUES (:lang, :book_id, :title, :author, :fann, :maslak, :century, :s3_prefix, "
                ":original_key, :original_size, :original_sha256, :text_key, :text_chars, :page_count, "
                ":content_source, :source, :source_page, :source_pdf, :ingested_at)",
                row,
            )
        for page in pages:
            con.execute(
                "INSERT INTO library_pages (lang, book_id, page_no, text) VALUES (?, ?, ?, ?)",
                (page.get("lang", "ur"), page["book_id"], page["page_no"], page["text"]),
            )
        con.commit()
    finally:
        con.close()
    return Library(str(db_path))


class EmptyCatalog:
    def search(self, *args, **kwargs):
        return []


class TextQualityTests(unittest.TestCase):
    def test_script_and_variant_checks(self):
        ok, reason = text.text_quality("xsZy‚W ( ðÉZgågzZ¿) ÂÈÊ", "ur")
        self.assertFalse(ok)
        self.assertIn("non_arabic_text", reason)
        clean_urdu = "یہ کتاب علم اور عمل کی اہمیت بیان کرتی ہے اور ہر مسلمان کے لیے مفید ہے۔"
        self.assertTrue(text.prose_quality(clean_urdu, "ur")[0])
        clean_arabic = "هذا كتاب في الفقه يبين أحكام الصلاة والصيام لجميع المسلمين."
        self.assertTrue(text.prose_quality(clean_arabic, "ar")[0])
        # Arabic text mislabeled as Urdu must not be served with an Urdu voice/font.
        ok, reason = text.prose_quality(clean_arabic, "ur")
        self.assertFalse(ok)
        self.assertIn("urdu_script_mismatch", reason)
        ok, reason = text.prose_quality("xsZy‚W " * 40, "hi")
        self.assertFalse(ok)
        self.assertIn("non_devanagari_text", reason)

    def test_clean_page_text_removes_noise_and_joins_wrapped_lines(self):
        raw = "۱۲\n\nیہ پہلا جملہ ہے۔\nدوسری سطر ہے۔\n\nhttps://example.org/x\n\n۳۴\n\nबनकर 4७०३ ४७"
        cleaned = text.clean_page_text(raw, "ur")
        self.assertNotIn("https://", cleaned)
        self.assertNotIn("\n۱۲\n", cleaned)
        self.assertNotIn("३४", cleaned)
        self.assertIn("یہ پہلا جملہ ہے۔ دوسری سطر ہے۔", cleaned)

    def test_combine_pages_drops_repeated_running_headers(self):
        combined = text.combine_pages(
            [
                "کتاب کا نام\n\nیہ پہلے صفحے کا اصل متن ہے اور اس میں بات مکمل ہے۔",
                "کتاب کا نام\n\nیہ دوسرے صفحے کا اصل متن ہے اور اس میں بھی بات مکمل ہے۔",
            ],
            "ur",
        )
        self.assertNotIn("کتاب کا نام", combined)
        self.assertIn("پہلے صفحے", combined)
        self.assertIn("دوسرے صفحے", combined)


class AudiobookExcerptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_excerpt_spans_multiple_pages_without_page_numbers(self):
        page_texts = [
            "یہ پہلے صفحے کا مسلسل متن ہے۔ اس میں کتاب کا موضوع بیان ہوتا ہے اور قاری کے لیے فائدہ ہے۔",
            "یہ دوسرے صفحے کا مسلسل متن ہے۔ اس میں بات آگے بڑھتی ہے اور علم کا نور پھیلتا ہے۔",
            "یہ تیسرے صفحے کا مسلسل متن ہے۔ اس میں مزید تفصیل ہے اور ہر بات واضح کی گئی ہے۔",
            "یہ چوتھے صفحے کا مسلسل متن ہے۔ اس میں اختتام کی بات ہے اور نصیحت موجود ہے۔",
        ]
        pages = [
            {"book_id": "clean1", "page_no": i + 1, "text": f"{i + 1}\n\n{t}"}
            for i, t in enumerate(page_texts)
        ]
        lib = make_library(
            self.root,
            [{"book_id": "clean1", "title": "کتاب", "page_count": 4, "content_source": "vlm_ocr"}],
            pages,
        )
        reading = podcast.daily_reading(EmptyCatalog(), lib, "2026-12-21", "ur")
        self.assertEqual(reading["book"]["book_id"], "clean1")
        self.assertTrue(reading["audiobook_excerpt"])
        self.assertGreaterEqual(reading["pages_read"], 2)
        self.assertGreater(reading["page_end"], reading["page"])
        present = [p for p in ("پہلے صفحے", "دوسرے صفحے", "تیسرے صفحے", "چوتھے صفحے") if p in reading["text"]]
        self.assertGreaterEqual(len(present), 2)
        # Page numbers are stripped from the continuous excerpt.
        for line in reading["text"].splitlines():
            self.assertFalse(line.strip().isdigit(), line)

    def test_garbled_book_is_skipped_for_readable_book(self):
        lib = make_library(
            self.root,
            [
                {"book_id": "bad1", "title": "Bad", "page_count": 2, "content_source": "pdftotext"},
                {"book_id": "good1", "title": "Good", "page_count": 2, "content_source": "vlm_ocr"},
            ],
            [
                {"book_id": "bad1", "page_no": 1, "text": "xsZy‚W ( ðÉZgågzZ¿) ÂÈÊ " * 20},
                {"book_id": "bad1", "page_no": 2, "text": "xsZy‚W ( ðÉZgågzZ¿) ÂÈÊ " * 20},
                {"book_id": "good1", "page_no": 1, "text": "یہ اچھی کتاب کا پہلا صفحہ ہے اور اس میں علم ہے۔ " * 5},
                {"book_id": "good1", "page_no": 2, "text": "یہ اچھی کتاب کا دوسرا صفحہ ہے اور اس میں بھی علم ہے۔ " * 5},
            ],
        )
        reading = podcast.daily_reading(EmptyCatalog(), lib, "2026-12-21", "ur")
        self.assertEqual(reading["book"]["book_id"], "good1")
        self.assertIn("اچھی کتاب", reading["text"])
        self.assertNotIn("xsZy", reading["text"])


class FrontendTypographyTests(unittest.TestCase):
    def test_ltr_chrome_and_local_arabic_urdu_fonts(self):
        static = Path(__file__).resolve().parents[1] / "app" / "static"
        html = (static / "index.html").read_text(encoding="utf-8")
        css = (static / "style.css").read_text(encoding="utf-8")
        js = (static / "app.js").read_text(encoding="utf-8")
        self.assertIn('<html lang="en" dir="ltr">', html)
        self.assertIn('Jameel Noori Nastaleeq', css)
        self.assertIn('Amiri Naskh', css)
        self.assertIn('Noto Sans Devanagari', css)
        for font in ("jameel-noori-nastaleeq.woff2", "Amiri-Regular.ttf", "Amiri-Bold.ttf", "NotoSansDevanagari.ttf"):
            self.assertTrue((static / "fonts" / font).is_file(), font)
        self.assertNotIn('body[dir="rtl"]', css)
        self.assertIn('.daily-text[lang="ur"]', css)
        self.assertIn('.reader-content[lang="ar"]', css)
        self.assertNotIn('document.documentElement.dir = rtl', js)
        self.assertIn('contentDirection', js)
        self.assertIn('Play audiobook', html)
        self.assertIn('daily-badge', js)


if __name__ == "__main__":
    unittest.main()
