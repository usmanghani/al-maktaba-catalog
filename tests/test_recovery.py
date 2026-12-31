"""Tests for recovery enqueuer, Drive resolver, and chunked OCR handling."""

from __future__ import annotations

import argparse
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ingest_library
import ocr_worker
import recover_skipped
from ingest_library import archive_pdf_files, drive_file_id, init_library_db, parse_drive_confirm_form
from maktaba.queue_store import enqueue_tasks, init_queue


def make_temp_recovery_env():
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    qcon = init_queue(root / "queue.sqlite")
    recover_skipped.init_recovery(qcon)
    cat_con = sqlite3.connect(str(root / "catalog.sqlite"))
    cat_con.row_factory = sqlite3.Row
    cat_con.execute(
        "CREATE TABLE books (lang TEXT, book_id TEXT, title TEXT, author TEXT, fann TEXT, "
        "maslak TEXT, century INTEGER, downloads INTEGER, year TEXT, source TEXT, page TEXT, "
        "pdf TEXT, work_key TEXT)"
    )
    lib_con = init_library_db(root / "library.sqlite")
    lib_con.row_factory = sqlite3.Row
    return tmp, root, qcon, cat_con, lib_con


def add_book(cat_con, lang, book_id, *, title="Book", pdf="https://example.com/a.pdf", work_key="", downloads=0):
    cat_con.execute(
        "INSERT INTO books VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lang, book_id, title, "Author", "fiqh", "", 10, downloads, "", "test",
         f"https://example.com/{book_id}", pdf, work_key),
    )
    cat_con.commit()


def add_task(qcon, lang, book_id, *, status="skipped", result=None, error=None,
             task_type="book", payload=None, source="test"):
    qcon.execute(
        "INSERT INTO tasks (lang, book_id, source, fann, priority, task_type, payload, "
        "status, attempts, max_attempts, result, error, created_at, available_at, finished_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (lang, book_id, source, "fiqh", 100, task_type,
         json.dumps(payload) if payload is not None else None, status, 1, 2,
         result, error, 1.0, 1.0, 2.0),
    )
    qcon.commit()
    return qcon.execute("SELECT id FROM tasks WHERE lang=? AND book_id=?", (lang, book_id)).fetchone()[0]


class DriveAndArchiveHelperTests(unittest.TestCase):
    def test_drive_file_id(self):
        self.assertEqual(drive_file_id("https://drive.google.com/uc?export=download&id=1AbcDEF_234567"), "1AbcDEF_234567")
        self.assertEqual(drive_file_id("https://drive.google.com/file/d/1AbcDEF_234567/view"), "1AbcDEF_234567")
        self.assertEqual(drive_file_id("https://example.com/file.pdf"), "")

    def test_parse_drive_confirm_form(self):
        html = (
            '<html><body><form id="download-form" action="https://drive.usercontent.google.com/download">'
            '<input type="hidden" name="id" value="FILE123">'
            '<input name="confirm" value="t">'
            '<input name="uuid" value="xyz">'
            '</form></body></html>'
        )
        url = parse_drive_confirm_form(html, "https://drive.google.com/uc?export=download&id=FILE123")
        self.assertIsNotNone(url)
        self.assertIn("id=FILE123", url)
        self.assertIn("confirm=t", url)
        self.assertIn("uuid=xyz", url)

    def test_archive_metadata_selects_originals_and_excludes_private_or_large(self):
        files = [
            {"name": "book.pdf", "size": "1000", "source": "original"},
            {"name": "book_bw.pdf", "size": "900", "source": "derivative"},
            {"name": "huge.pdf", "size": "999999999", "source": "original"},
            {"name": "secret.pdf", "size": "10", "source": "original", "private": "true"},
            {"name": "notes.txt", "size": "10", "source": "original"},
        ]
        out = ingest_library._archive_pdfs_from_files("item1", files, 200 * 1024 * 1024)
        self.assertEqual([p["name"] for p in out], ["book.pdf"])

    def test_resolve_archive_preferred_pdf_and_txt(self):
        files = [
            {"name": "vol1.pdf", "size": "1000", "source": "original"},
            {"name": "vol2.pdf", "size": "1000", "source": "original"},
            {"name": "vol2_djvu.txt", "size": "100", "source": "derivative"},
        ]
        with mock.patch.object(ingest_library, "_archive_metadata", return_value=files):
            resolved = ingest_library.resolve_archive_item("item1", 10**9, preferred_pdf="vol2.pdf")
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved["pdf_name"], "vol2.pdf")
        self.assertIn("vol2_djvu.txt", resolved["txt_url"])
        with mock.patch.object(ingest_library, "_archive_metadata", return_value=files):
            self.assertIsNone(ingest_library.resolve_archive_item("item1", 10**9))


class RecoveryEnqueuerTests(unittest.TestCase):
    def test_ocr_claim_not_blocked_by_same_source_book_task(self):
        from maktaba.queue_store import claim_task
        tmp, root, qcon, cat_con, lib_con = make_temp_recovery_env()
        try:
            add_task(qcon, "ar", "book-src", status="queued", task_type="book", source="dawateislami")
            add_task(qcon, "ar", "__ocr__:book-src", status="queued", task_type="ocr",
                     source="dawateislami", payload={"catalog_book_id": "book-src", "lang": "ar"})
            book_task = claim_task(qcon, "w-book", max_per_source=1, allowed_types=["book"])
            self.assertIsNotNone(book_task)
            self.assertEqual(book_task["task_type"], "book")
            self.assertIsNone(claim_task(qcon, "w-ocr-blocked", max_per_source=1, allowed_types=["ocr"]))
            ocr_task = claim_task(
                qcon, "w-ocr", max_per_source=1, allowed_types=["ocr"],
                same_type_source_limit=True,
            )
            self.assertIsNotNone(ocr_task)
            self.assertEqual(ocr_task["task_type"], "ocr")
        finally:
            qcon.close(); cat_con.close(); lib_con.close(); tmp.cleanup()

    def test_recovery_groups_preserve_original_and_record_provenance(self):
        tmp, root, qcon, cat_con, lib_con = make_temp_recovery_env()
        try:
            add_book(cat_con, "ar", "book-ocr", downloads=500)
            add_book(cat_con, "ar", "book-large", downloads=10)
            add_book(cat_con, "ur", "book-html", pdf="https://drive.google.com/uc?export=download&id=1234567890", downloads=5)
            add_book(cat_con, "en", "book-alt-1", work_key="same-work", downloads=1)
            add_book(cat_con, "en", "book-alt-2", work_key="same-work", downloads=1)
            add_book(cat_con, "ar", "archive-single", downloads=1)
            add_book(cat_con, "ar", "archive-multi", downloads=1)
            # alternate copy already archived
            lib_con.execute(
                "INSERT INTO library (lang, book_id, title, author, fann, s3_prefix, original_key, "
                "original_size, original_sha256, text_key, text_chars, page_count, content_source, "
                "source, source_page, source_pdf, ingested_at) VALUES "
                "('en','book-alt-2','x','','','p','k',0,'','t',0,1,'pdftotext','','','','now')"
            )
            lib_con.commit()
            original_rows = {
                "exists": add_task(qcon, "ar", "book-exists", result="skip:exists"),
                "too_large": add_task(qcon, "ar", "book-large", result="skip:download:too_large:25000000"),
                "html": add_task(qcon, "ur", "book-html", result="skip:download:html_response"),
                "failed_drive": add_task(qcon, "en", "book-alt-1", status="failed", error="skip:download:download_error:HTTP Error 404"),
                "ocr": add_task(qcon, "ar", "book-ocr", result="skip:no_text:0"),
                "archive_single": add_task(qcon, "ar", "archive-single", result="skip:archive_no_single_pdf", source="archive"),
                "archive_multi": add_task(qcon, "ar", "archive-multi", result="skip:archive_no_single_pdf", source="archive"),
            }
            s1 = recover_skipped.recover_exists(qcon)
            self.assertEqual(s1["marked"], 1)
            s2 = recover_skipped.recover_too_large(qcon, cat_con, lib_con, limit=10, max_mb=150)
            self.assertEqual(s2["enqueued"], 1)
            s3 = recover_skipped.recover_drive(qcon, cat_con, lib_con, limit=10, max_mb=150)
            # book-html re-queued; book-alt-1 recovered through work_key alternate copy
            self.assertEqual(s3["enqueued"], 1)
            self.assertEqual(s3["alternate_copy"], 1)
            s4 = recover_skipped.recover_ocr(qcon, cat_con, lib_con, limit=10, chunk_pages=25)
            self.assertEqual(s4["enqueued"], 1)
            with mock.patch.object(recover_skipped, "archive_pdf_files", side_effect=[
                [{"name": "single.pdf", "size": 5_000_000, "url": "https://archive.org/download/a/single.pdf", "source": "original"}],
                [
                    {"name": "vol1.pdf", "size": 1000, "url": "u1", "source": "original"},
                    {"name": "vol2.pdf", "size": 1000, "url": "u2", "source": "original"},
                ],
            ]):
                s5 = recover_skipped.recover_archive(
                    qcon, cat_con, lib_con, metadata_limit=10, file_limit=10, max_mb=200
                )
            self.assertEqual(s5["single_pdf_enqueued"], 1)
            self.assertEqual(s5["multi_pdf_items"], 1)
            self.assertEqual(s5["archive_files_enqueued"], 2)

            # Original skipped/failed rows are untouched provenance.
            for key, task_id in original_rows.items():
                row = qcon.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
                if key == "failed_drive":
                    self.assertEqual(row["status"], "failed")
                else:
                    self.assertEqual(row["status"], "skipped")

            # New recovery tasks and payloads.
            large = qcon.execute("SELECT * FROM tasks WHERE book_id='__recover__:large:book-large'").fetchone()
            self.assertEqual(large["task_type"], "book")
            self.assertEqual(json.loads(large["payload"])["max_mb"], 150.0)
            ocr = qcon.execute("SELECT * FROM tasks WHERE book_id='__ocr__:book-ocr'").fetchone()
            self.assertEqual(ocr["task_type"], "ocr")
            op = json.loads(ocr["payload"])
            self.assertEqual(op["page_chunk"], 25)
            self.assertEqual(op["page_start"], 1)
            archive_files = qcon.execute(
                "SELECT * FROM tasks WHERE task_type='archive_file' ORDER BY book_id"
            ).fetchall()
            self.assertEqual(len(archive_files), 2)
            self.assertTrue(all(t["source"] == "archivefile" for t in archive_files))
            for t in archive_files:
                payload = json.loads(t["payload"])
                self.assertIn("candidate", payload)
                self.assertEqual(payload["max_mb"], 200.0)
                self.assertIn("archive_pdf", payload)
            single = qcon.execute("SELECT * FROM tasks WHERE book_id='__recover__:archive:archive-single'").fetchone()
            self.assertEqual(json.loads(single["payload"])["archive_pdf"], "single.pdf")
            # Recovery links recorded.
            links = qcon.execute("SELECT group_name, COUNT(*) n FROM recovery_links GROUP BY group_name").fetchall()
            by_group = {r["group_name"]: r["n"] for r in links}
            self.assertGreaterEqual(by_group.get("too_large", 0), 1)
            self.assertGreaterEqual(by_group.get("drive", 0), 2)
            self.assertGreaterEqual(by_group.get("ocr", 0), 1)
            self.assertGreaterEqual(by_group.get("archive_multi", 0), 3)
            # Running again is idempotent (no duplicate tasks/links explosion).
            before_tasks = qcon.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            recover_skipped.recover_too_large(qcon, cat_con, lib_con, limit=10, max_mb=150)
            recover_skipped.recover_ocr(qcon, cat_con, lib_con, limit=10, chunk_pages=25)
            after_tasks = qcon.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            self.assertEqual(before_tasks, after_tasks)
            rep = recover_skipped.build_report(qcon)
            self.assertIn("recovery_outcomes", rep)
        finally:
            qcon.close(); cat_con.close(); lib_con.close(); tmp.cleanup()

    def test_recovery_cycle_respects_ocr_queue_target(self):
        tmp, root, qcon, cat_con, lib_con = make_temp_recovery_env()
        try:
            add_book(cat_con, "ar", "book-cycle", downloads=100)
            original_id = add_task(qcon, "ar", "book-cycle", result="skip:no_text:0")
            args = argparse.Namespace(
                dry_run=False, exists=False, ocr=True, ocr_limit=5, ocr_queue_target=1,
                ocr_chunk_pages=25, too_large=False, too_large_limit=1, too_large_max_mb=150.0,
                drive=False, drive_limit=1, drive_max_mb=150.0, archive=False,
                archive_metadata_limit=1, archive_file_limit=1, archive_max_mb=200.0,
                max_queue_depth=400,
            )
            summary = recover_skipped.run_recovery_cycle(qcon, cat_con, lib_con, args, run_all=False)
            self.assertEqual(summary["groups"]["ocr"]["enqueued"], 1)
            self.assertEqual(summary["ocr_pending_after"], 1)
            # Target reached: second cycle does not enqueue another OCR task.
            summary2 = recover_skipped.run_recovery_cycle(qcon, cat_con, lib_con, args, run_all=False)
            self.assertEqual(summary2["groups"]["ocr"]["enqueued"], 0)
            self.assertEqual(qcon.execute("SELECT status FROM tasks WHERE id=?", (original_id,)).fetchone()[0], "skipped")
        finally:
            qcon.close(); cat_con.close(); lib_con.close(); tmp.cleanup()

    def test_archive_file_title_and_id(self):
        self.assertEqual(recover_skipped.archive_file_title("Tafsir", "Tafsir_Volume_01.pdf"), "Tafsir — Tafsir_Volume_01")
        self.assertEqual(recover_skipped.archive_file_title("Tafsir", "Tafsir.pdf"), "Tafsir")
        bid = recover_skipped.archive_file_book_id("ar", "item-1", "vol1.pdf")
        self.assertTrue(bid.startswith("archivefile:ar:item-1:"))


class DriveDownloadTests(unittest.TestCase):
    def test_download_url_follows_drive_confirm_form(self):
        class FakeResponse:
            def __init__(self, ctype, body, url):
                self.headers = {"Content-Type": ctype}
                self._body = body
                self._pos = 0
                self._url = url
            def read(self, n=-1):
                if self._pos >= len(self._body):
                    return b""
                if n is None or n < 0:
                    chunk = self._body[self._pos:]
                    self._pos = len(self._body)
                    return chunk
                chunk = self._body[self._pos:self._pos + n]
                self._pos += len(chunk)
                return chunk
            def geturl(self):
                return self._url
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        calls = []
        responses = [
            FakeResponse("text/html", b'<form action="https://drive.usercontent.google.com/download"><input name="confirm" value="abc"></form>', "https://drive.google.com/uc?export=download&id=FILE12345678"),
            FakeResponse("application/pdf", b"%PDF-1.4 test pdf bytes", "https://drive.usercontent.google.com/download?id=FILE12345678&confirm=abc"),
        ]
        class FakeOpener:
            def open(self, req, timeout=0):
                calls.append(req.full_url)
                return responses.pop(0)
        with tempfile.TemporaryDirectory() as td:
            dest = Path(td) / "x.pdf"
            with mock.patch.object(ingest_library.urllib.request, "build_opener", return_value=FakeOpener()):
                ok, kind, size, sha = ingest_library.download_url(
                    "https://drive.google.com/file/d/FILE12345678/view", dest, 1024 * 1024
                )
            self.assertTrue(ok)
            self.assertEqual(kind, "pdf")
            self.assertEqual(size, len(b"%PDF-1.4 test pdf bytes"))
            self.assertEqual(len(calls), 2)
            self.assertIn("drive.usercontent.google.com", calls[0])
            self.assertIn("confirm=abc", calls[1])


class ChunkedOcrTests(unittest.TestCase):
    def test_chunked_ocr_preserves_pages_and_enqueues_continuation(self):
        tmp, root, qcon, cat_con, lib_con = make_temp_recovery_env()
        try:
            add_book(cat_con, "ar", "book-chunk", pdf="https://example.com/chunk.pdf")
            args = argparse.Namespace(
                max_mb=80.0, max_pages=0, page_dpi=150, page_max_dim=1400,
                page_concurrency=1, model="test-model", backend="openrouter", base_url="",
                max_tokens=512, min_text_chars=5, bucket="b", profile="p",
            )
            work_root = root / "work"
            work_root.mkdir()
            task = {
                "id": 7, "lang": "ar", "book_id": "__ocr__:book-chunk", "source": "test",
                "priority": 1500, "payload": json.dumps({
                    "catalog_book_id": "book-chunk", "lang": "ar",
                    "page_start": 1, "page_chunk": 25,
                }),
            }

            def fake_download(url, dest, max_bytes):
                dest.write_bytes(b"%PDF-1.4 fake")
                return True, "pdf", 11, "sha"

            def fake_parse(pdf_path, pages_dir, **kwargs):
                pages_dir = Path(pages_dir)
                pages_dir.mkdir(parents=True, exist_ok=True)
                first = kwargs.get("first_page") or 1
                last = kwargs.get("last_page") or (first + 1)
                out = []
                for pno in range(first, last + 1):
                    img = pages_dir / f"raw-{pno}.jpg"
                    img.write_bytes(b"jpg")
                    out.append({"text": f"page text {pno}", "model": "test-model", "backend": "openrouter", "image": str(img)})
                return out

            with mock.patch("ingest_library.download_url", side_effect=fake_download), \
                 mock.patch.object(ocr_worker, "pdf_page_count", return_value=60), \
                 mock.patch.object(ocr_worker, "parse_pdf", side_effect=fake_parse), \
                 mock.patch.object(ocr_worker, "aws_upload", return_value=None), \
                 mock.patch.object(ocr_worker, "sync_pages_to_s3", return_value=None), \
                 mock.patch("maktaba.search.index_book", return_value=None):
                res = ocr_worker.process_ocr_task(task, cat_con, lib_con, args, work_root, qcon=qcon)
            self.assertTrue(res.startswith("ingested:ocr_chunk:1-25/60"))
            self.assertEqual(lib_con.execute("SELECT page_count FROM library WHERE book_id='book-chunk'").fetchone()[0], 60)
            self.assertEqual(lib_con.execute("SELECT COUNT(*) FROM library_pages WHERE book_id='book-chunk'").fetchone()[0], 25)
            chunks = lib_con.execute("SELECT page_start,page_end,total_pages FROM ocr_chunks WHERE book_id='book-chunk'").fetchall()
            self.assertEqual([tuple(c) for c in chunks], [(1, 25, 60)])
            nxt = qcon.execute("SELECT * FROM tasks WHERE task_type='ocr' AND book_id='__ocr__:book-chunk__p26'").fetchone()
            self.assertIsNotNone(nxt)
            self.assertEqual(json.loads(nxt["payload"])["page_start"], 26)

            # Process the next chunk: page 1-25 must be preserved and continuation p51 enqueued.
            task2 = {"id": int(nxt["id"]), "lang": "ar", "book_id": nxt["book_id"], "source": "test",
                     "priority": 1500, "payload": nxt["payload"]}
            with mock.patch("ingest_library.download_url", side_effect=fake_download), \
                 mock.patch.object(ocr_worker, "pdf_page_count", return_value=60), \
                 mock.patch.object(ocr_worker, "parse_pdf", side_effect=fake_parse), \
                 mock.patch.object(ocr_worker, "aws_upload", return_value=None), \
                 mock.patch.object(ocr_worker, "sync_pages_to_s3", return_value=None), \
                 mock.patch("maktaba.search.index_book", return_value=None):
                res2 = ocr_worker.process_ocr_task(task2, cat_con, lib_con, args, work_root, qcon=qcon)
            self.assertTrue(res2.startswith("ingested:ocr_chunk:26-50/60"))
            pnos = [r[0] for r in lib_con.execute(
                "SELECT page_no FROM library_pages WHERE book_id='book-chunk' ORDER BY page_no"
            ).fetchall()]
            self.assertEqual(pnos, list(range(1, 51)))
            self.assertIsNotNone(qcon.execute(
                "SELECT 1 FROM tasks WHERE task_type='ocr' AND book_id='__ocr__:book-chunk__p51'"
            ).fetchone())
        finally:
            qcon.close(); cat_con.close(); lib_con.close(); tmp.cleanup()


    def test_incremental_chunk_saves_partial_and_skips_nonempty(self):
        tmp, root, qcon, cat_con, lib_con = make_temp_recovery_env()
        try:
            add_book(cat_con, "ur", "book-inc", pdf="https://example.com/inc.pdf")
            lib_con.execute(
                "INSERT INTO library_pages (lang, book_id, page_no, text) VALUES ('ur','book-inc',2,'already done page two')"
            )
            lib_con.commit()
            args = argparse.Namespace(
                max_mb=80.0, max_pages=0, page_dpi=150, page_max_dim=1400,
                page_concurrency=1, model="test-model", backend="openrouter", base_url="",
                max_tokens=512, min_text_chars=5, bucket="b", profile="p",
            )
            work_root = root / "work-inc"
            work_root.mkdir()
            task = {
                "id": 11, "lang": "ur", "book_id": "__ocr__:book-inc__recover_1-6", "source": "test",
                "priority": 9500, "payload": json.dumps({
                    "catalog_book_id": "book-inc", "lang": "ur",
                    "page_start": 1, "page_chunk": 6, "incremental": True, "chain": False,
                }),
            }

            def fake_download(url, dest, max_bytes):
                dest.write_bytes(b"%PDF-1.4 fake")
                return True, "pdf", 11, "sha"

            def partial_parse(pdf_path, pages_dir, **kwargs):
                pages_dir = Path(pages_dir)
                pages_dir.mkdir(parents=True, exist_ok=True)
                first, last = kwargs.get("first_page") or 1, kwargs.get("last_page") or 1
                out = []
                for pno in range(first, last + 1):
                    img = pages_dir / f"p{pno}.jpg"
                    img.write_bytes(b"jpg")
                    if pno == 4:
                        out.append({"text": "", "error": "truncated", "model": "m", "image": str(img)})
                    else:
                        out.append({"text": f"recovered text {pno}", "model": "m", "backend": "openrouter", "image": str(img)})
                return out

            patches = (
                mock.patch("ingest_library.download_url", side_effect=fake_download),
                mock.patch.object(ocr_worker, "pdf_page_count", return_value=6),
                mock.patch.object(ocr_worker, "aws_upload", return_value=None),
                mock.patch.object(ocr_worker, "sync_pages_to_s3", return_value=None),
            )
            for p in patches:
                p.start()
            try:
                with mock.patch.object(ocr_worker, "parse_pdf", side_effect=partial_parse):
                    with self.assertRaisesRegex(RuntimeError, "partial_saved"):
                        ocr_worker.process_ocr_task(task, cat_con, lib_con, args, work_root, qcon=qcon)

                rows = dict(lib_con.execute("SELECT page_no, text FROM library_pages WHERE book_id='book-inc'").fetchall())
                self.assertNotIn(4, rows)
                self.assertEqual(rows[2], "already done page two")
                for p in (1, 3, 5, 6):
                    self.assertEqual(rows[p], f"recovered text {p}")

                calls = []

                def second_parse(pdf_path, pages_dir, **kwargs):
                    calls.append((kwargs.get("first_page"), kwargs.get("last_page")))
                    return [
                        {"text": f"recovered text {p}", "model": "m", "backend": "openrouter", "image": str(_mkimg(pages_dir, p))}
                        for p in range(kwargs["first_page"], kwargs["last_page"] + 1)
                    ]

                def _mkimg(d, p):
                    path = Path(d) / f"p{p}.jpg"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"jpg")
                    return path

                with mock.patch.object(ocr_worker, "parse_pdf", side_effect=second_parse):
                    res = ocr_worker.process_ocr_task(task, cat_con, lib_con, args, work_root, qcon=qcon)
                self.assertTrue(res.startswith("ingested:ocr_chunk:1-6/6:"), res)
                self.assertEqual(calls, [(4, 4)])
                nxt = qcon.execute("SELECT COUNT(*) FROM tasks WHERE task_type='ocr'").fetchone()[0]
                self.assertEqual(nxt, 0)
            finally:
                for p in patches:
                    p.stop()
        finally:
            qcon.close(); cat_con.close(); lib_con.close(); tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
