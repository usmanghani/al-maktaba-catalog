"""Page alignment, typesetting and caching of archived books."""

import io
import json
import shutil
import sqlite3
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from reportlab.pdfgen import canvas

from ingest_library import init_library_db
from maktaba import page_render
from maktaba.documents import Documents, fold
from maktaba.library import Library
from maktaba.queue_store import init_queue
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

    def ingest_scan(self, xml_pages):
        """Ingest a 3-page archive.org scan without a text layer, as most of them are."""
        import ingest_library as ingest
        from reportlab.pdfgen import canvas
        tmp = Path(tempfile.mkdtemp(prefix="maktaba-ingest-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        scan = tmp / "scan.pdf"
        pdf = canvas.Canvas(str(scan), pagesize=(300, 450))
        for _ in range(3):
            pdf.rect(50, 50, 100, 100)
            pdf.showPage()
        pdf.save()

        def download(url, dest, max_bytes):
            shutil.copyfile(scan, dest)
            return True, "pdf", scan.stat().st_size, "sha"

        con = init_library_db(tmp / "library.sqlite")
        self.addCleanup(con.close)
        prose = "\n".join(PROSE * 4)
        resolved = {"pdf_url": "https://archive.org/download/x/x.pdf", "txt_url": "https://archive.org/download/x/x_djvu.txt"}
        with mock.patch.object(ingest, "resolve_archive_item", return_value=resolved), \
             mock.patch.object(ingest, "download_pdf_cached", side_effect=download), \
             mock.patch.object(ingest, "aws_upload"), \
             mock.patch.object(ingest.urllib.request, "urlopen", return_value=io.BytesIO(prose.encode())), \
             mock.patch("maktaba.documents.archive_page_texts", return_value=[prose if p else "" for p in xml_pages]):
            status = ingest.ingest_one({"lang": "en", "book_id": "x", "source": "archive", "title": "X"}, con, "b", "p",
                                       1 << 20, 100, tmp, False, decouple_search=True)
        self.assertTrue(status.startswith("ingested"), status)
        aligned = con.execute("SELECT page_aligned FROM library").fetchone()[0]
        return aligned, [bool(r[0]) for r in con.execute("SELECT text FROM library_pages ORDER BY page_no")]

    def test_scanned_archive_book_is_stored_by_page(self):
        self.assertEqual(self.ingest_scan([True, False, True]), (1, [True, False, True]))

    def test_text_of_another_edition_is_not_called_aligned(self):
        self.assertEqual(self.ingest_scan([True, True])[0], 0)


class RealignTests(unittest.TestCase):
    """Books stored as text chunks are rewritten page by page."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maktaba-realign-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.library, self.queue = self.tmp / "library.sqlite", self.tmp / "queue.sqlite"
        self.book_dir = self.tmp / "library/en/b"
        self.book_dir.mkdir(parents=True)
        write_pdf(self.book_dir / "book.pdf")
        (self.book_dir / "metadata.json").write_text(json.dumps({"title": "Book", "page_count": 2}))
        init_queue(self.queue).close()
        patch = mock.patch.object(page_render, "AGENTFS_ROOT", self.tmp)
        patch.start()
        self.addCleanup(patch.stop)

    def realign(self, source, url="https://archive.org/download/b/b.pdf", chars=300):
        import realign_library
        con = init_library_db(self.library)
        self.addCleanup(con.close)
        con.execute(
            "INSERT INTO library (lang, book_id, title, s3_prefix, original_key, original_size, original_sha256, text_key, "
            "text_chars, page_count, content_source, source_pdf, ingested_at) VALUES ('en', 'b', 'Book', 'library/en/b', "
            "'library/en/b/book.pdf', 1, '', 'library/en/b/content.txt', ?, 2, ?, ?, '')", (chars, source, url))
        con.executemany("INSERT INTO library_pages (lang, book_id, page_no, text) VALUES ('en','b',?,?)", [(1, "chunk"), (2, "chunk")])
        con.commit()
        with mock.patch.object(realign_library, "log"):
            code = realign_library.main(["--library-db", str(self.library), "--queue-db", str(self.queue), "--passes", "1"])
        self.pages = [r[0] for r in con.execute("SELECT text FROM library_pages ORDER BY page_no")]
        self.row = con.execute("SELECT page_aligned, page_count, content_source FROM library").fetchone()
        self.failures = con.execute("SELECT count(*) FROM realign_failures").fetchone()[0]
        queue = sqlite3.connect(self.queue)
        self.queued = queue.execute("SELECT count(*) FROM tasks WHERE task_type='index' AND status='queued'").fetchone()[0]
        queue.close()
        return code

    def test_pdf_text_is_stored_by_page(self):
        self.assertEqual(self.realign("pdftotext"), 0)
        self.assertEqual((self.row, self.queued), ((1, 3, "pdftotext"), 1))
        self.assertEqual([bool(p) for p in self.pages], [False, True, True])
        self.assertIn("lantern", self.pages[2])
        self.assertEqual(json.loads((self.book_dir / "metadata.json").read_text())["page_count"], 3)
        self.assertEqual((self.book_dir / "content.txt").read_text().count("\f"), 2)

    def test_archive_text_is_used_when_it_fits_the_pdf(self):
        with mock.patch("maktaba.documents.archive_page_texts", return_value=["", "one " * 60, "two " * 60]) as fetch:
            self.realign("archive_djvu")
        fetch.assert_called_once_with("https://archive.org/download/b/b_djvu.xml")
        self.assertEqual((self.row, self.pages[2][:3]), ((1, 3, "archive_djvu"), "two"))

    def test_impossible_book_keeps_its_text_and_is_not_retried(self):
        self.assertEqual(self.realign("pdftotext", chars=100000), 0)
        self.assertEqual((self.row[0], self.pages, self.failures, self.queued), (0, ["chunk", "chunk"], 1, 0))

    def test_archive_outage_leaves_the_book_for_later(self):
        outage = urllib.error.HTTPError("u", 500, "down", None, None)
        with mock.patch("maktaba.documents.archive_page_texts", side_effect=outage):
            self.assertEqual(self.realign("archive_djvu"), 1)
        self.assertEqual((self.row[0], self.pages, self.failures), (0, ["chunk", "chunk"], 0))


if __name__ == "__main__":
    unittest.main()
