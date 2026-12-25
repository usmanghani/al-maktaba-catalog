"""Page alignment, typesetting and caching of archived books."""

import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reportlab.pdfgen import canvas

from ingest_library import init_library_db
from maktaba import page_render
from maktaba.documents import Documents, fold
from maktaba.library import Library
from maktaba.page_layout import Line, Word, blocks_from_lines, blocks_from_text, blocks_text, tidy

PROSE = [
    "This is the first line of a paragraph that is long enough to fill",
    "the whole measure of the page and it continues on the next line of",
    "the book until the thought that the author had in mind is ended.",
]


def write_pdf(path: Path) -> None:
    pdf = canvas.Canvas(str(path), pagesize=(400, 600))
    pdf.showPage()  # blank cover: text extraction that drops it shifts every later page
    pdf.setFont("Helvetica-Bold", 20)
    pdf.drawCentredString(200, 520, "The Chapter of Prayer")
    pdf.setFont("Helvetica", 10)
    for i, line in enumerate(PROSE):
        pdf.drawString(40, 470 - i * 14, line)
    pdf.drawCentredString(200, 20, "2")
    pdf.showPage()
    pdf.setFont("Helvetica", 10)
    for i, line in enumerate(PROSE):
        pdf.drawString(40, 470 - i * 14, line.replace("paragraph", "lantern"))
    pdf.showPage()
    pdf.save()


class DocumentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maktaba-docs-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.pdf = self.tmp / "book.pdf"
        write_pdf(self.pdf)
        con = init_library_db(self.tmp / "library.sqlite")
        con.execute(
            "INSERT INTO library (lang, book_id, title, s3_prefix, original_key, original_size, original_sha256, text_key, "
            "text_chars, page_count, content_source, source_pdf, ingested_at) VALUES ('en', 'b', 'Book', 'library/en/b', "
            "'library/en/b/book.pdf', 1, '', '', 1, 2, 'archive_djvu', 'https://example.org/b.pdf', '')")
        # Ingest split this text by length, so its page numbers are wrong.
        con.executemany("INSERT INTO library_pages (lang, book_id, page_no, text) VALUES ('en','b',?,?)", [(1, "wrong"), (2, "wrong")])
        con.commit()
        con.close()
        self.docs = Documents(Library(str(self.tmp / "library.sqlite")), str(self.tmp / "documents.sqlite"))
        patch = mock.patch.object(page_render, "ensure_pdf", return_value=self.pdf)
        self.ensure_pdf = patch.start()
        self.addCleanup(patch.stop)

    def test_pages_follow_the_pdf(self):
        info = self.docs.info("en", "b")
        self.assertEqual((info["page_count"], info["aspects"]), (3, [1.5, 1.5, 1.5]))
        self.assertFalse(self.docs.page("en", "b", 1)["text_ok"])
        page = self.docs.page("en", "b", 2)
        self.assertEqual([b["r"] for b in page["blocks"]], ["heading", "paragraph", "folio"])
        self.assertEqual(page["blocks"][1]["t"], " ".join(PROSE))
        self.assertIn("lantern", self.docs.page("en", "b", 3)["text"])
        with self.assertRaises(ValueError):
            self.docs.page("en", "b", 4)
        self.assertIsNone(self.docs.page("en", "missing", 1))

    def test_search_reports_pdf_pages_within_range(self):
        found = self.docs.search("en", "b", "LANTERN line")
        self.assertEqual([m["page"] for m in found["matches"]], [3])
        self.assertIn("⟦lantern⟧", found["matches"][0]["snippet"])
        self.assertEqual(self.docs.search("en", "b", "lantern", first=1, last=2)["total"], 0)

    def test_unreachable_pdf_falls_back_to_stored_text(self):
        self.ensure_pdf.return_value = None
        info = self.docs.info("en", "b")
        self.assertEqual((info["page_count"], info["image_available"]), (2, False))

    def test_transcription_is_cached_and_capped(self):
        text = "The Book of Light\n\nThis is the text of the page and it is read by all of the people in the house."
        with mock.patch.object(page_render, "ensure_page_image", return_value=self.pdf), \
                mock.patch("maktaba.page_parser.parse_image", return_value={"text": text}) as ocr:
            page = self.docs.transcribe("en", "b", 1, user_id=1, daily_limit=1)
            self.assertEqual([b["r"] for b in page["blocks"]], ["heading", "paragraph"])
            self.docs.transcribe("en", "b", 1, user_id=1, daily_limit=1)
            ocr.assert_called_once()
        self.assertTrue(self.docs.page("en", "b", 1)["text_ok"])


class LayoutTests(unittest.TestCase):
    def test_rtl_words_follow_position_and_couplets_keep_order(self):
        def line(y, *cells):
            words = [Word(x, x + 60, t) for x, t in cells]
            return Line(min(w.x0 for w in words), y, max(w.x1 for w in words), y + 10, words)
        rows = [line(100 + i * 16, (300, "الحمد"), (235, "لله"), (170, "رب"), (105, "العالمين"), (40, "الرحمن")) for i in range(3)]
        rows.append(line(200, (260, "صدر"), (60, "عجز")))
        blocks = blocks_from_lines(rows, 400, 600)
        self.assertTrue(blocks[0]["t"].startswith("الحمد لله رب العالمين الرحمن"))

    def test_plain_transcription_structure(self):
        blocks = blocks_from_text("٦٢\n\nباب الصلاة\n\nقال رسول الله صلى الله عليه وسلم في هذا الباب كلاما طويلا.\nثم قال بعد ذلك.\n\n---\n\n(1) رواه مسلم")
        self.assertEqual([b["r"] for b in blocks], ["folio", "heading", "paragraph", "rule", "footnote"])
        self.assertNotIn("٦٢", blocks_text(blocks))

    def test_tidy_and_fold(self):
        self.assertEqual(tidy("ﻳ ــﺼﻞ"), "يصل")
        self.assertEqual(fold("كِتَابٌ"), fold("کتاب"))


class IngestPagesTests(unittest.TestCase):
    def test_blank_pages_keep_their_place(self):
        from ingest_library import normalize_text, split_pages
        # pdftotext output of a PDF whose first and third pages are blank.
        text = normalize_text("\fsecond page\n\f\f" + "long line\n" * 2000 + "\f")
        pages = split_pages(text)
        self.assertEqual([bool(p) for p in pages], [False, True, False, True])
        self.assertEqual(pages[1], "second page")
        self.assertEqual(split_pages(normalize_text("\f\f\f")), [])


if __name__ == "__main__":
    unittest.main()
