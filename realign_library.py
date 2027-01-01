#!/usr/bin/env python3
"""Give stored books one text entry per PDF page.

Books whose text was split by length carry page numbers that are not the PDF's.
This job re-reads each of them (``library.page_aligned = 0``), stores the text
page by page, and queues the book for search indexing.  It can be stopped and
restarted at any time: finished books are marked in the library itself.

A book that cannot be aligned keeps its text; the reason is recorded in
``realign_failures`` and it is skipped until ``--retry-failed``.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ingest_library import (
    extract_pdf_text, init_library_db, normalize_text, paged_archive_text, pdf_page_count, resolve_archive_item,
    split_pages, text_quality_ok,
)
from maktaba import page_render
from maktaba.queue_store import connect_queue, enqueue_index_task

FAILURES_SCHEMA = """
CREATE TABLE IF NOT EXISTS realign_failures (
    lang TEXT NOT NULL, book_id TEXT NOT NULL, reason TEXT NOT NULL, tried_at REAL NOT NULL,
    PRIMARY KEY (lang, book_id)
)
"""
MAX_PAGES = 2000  # Same cap as ingestion.
ARCHIVE_URL = re.compile(r"^https?://(?:www\.)?archive\.org/download/", re.I)


class CannotAlign(Exception):
    """Permanent: trying again would give the same answer."""


def log(message: str) -> None:
    print(f"{time.strftime('%H:%M:%S')} {message}", flush=True)


def archive_text(book: Dict[str, Any], pdf: Path) -> Tuple[str, str]:
    """(paged text, PDF URL) from archive.org; text is '' when it does not fit this PDF."""
    url = book["source_pdf"] or ""
    text_url = url
    if not ARCHIVE_URL.match(url):
        resolved = resolve_archive_item(book["book_id"], page_render.MAX_PDF_MB * 1024 * 1024)
        if not resolved or not resolved["txt_url"]:
            return "", url
        url, text_url = resolved["pdf_url"], resolved["txt_url"]
    try:
        return paged_archive_text(text_url, pdf_page_count(pdf)), url
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403, 404):
            return "", url
        raise


def pdf_text(book: Dict[str, Any], pdf: Path) -> str:
    """The PDF's own text with one form feed per page, or ''."""
    with tempfile.TemporaryDirectory(prefix="realign-") as tmp:
        # pdftotext seeks all over the file, which is very slow on the S3 mount.
        local = Path(shutil.copyfile(pdf, Path(tmp) / "book.pdf"))
        raw = extract_pdf_text(local)
        if not raw or raw.count("\f") != pdf_page_count(local):
            return ""
    return normalize_text(raw, book["source"])


def page_texts(book: Dict[str, Any], pdf: Path) -> Tuple[List[str], str, str]:
    """(pages, content_source, source_pdf) for a book."""
    source, url = book["content_source"], book["source_pdf"]
    if source == "archive_djvu":
        text, url = archive_text(book, pdf)
        if not text:
            text, source, url = pdf_text(book, pdf), "pdftotext", book["source_pdf"]
            if not text_quality_ok(text, book["lang"])[0]:
                raise CannotAlign("archive.org text does not match the PDF and the PDF has no usable text")
    else:
        text = pdf_text(book, pdf)
    pages = split_pages(text)[:MAX_PAGES] if text else []
    if not pages:
        raise CannotAlign("no text could be extracted page by page")
    # The stored text was good enough to publish; never replace it with a fragment.
    if sum(map(len, pages)) < 0.5 * book["text_chars"]:
        raise CannotAlign(f"only {sum(map(len, pages))} of {book['text_chars']} characters found")
    return pages, source, url


def save(con: sqlite3.Connection, book: Dict[str, Any], pages: List[str], source: str, url: str) -> bool:
    """Replace the book's pages; False when something else rewrote the book meanwhile."""
    key = (book["lang"], book["book_id"])
    chars = sum(map(len, pages))
    prefix = page_render.AGENTFS_ROOT / book["s3_prefix"]
    metadata = json.loads((prefix / "metadata.json").read_text(encoding="utf-8"))
    metadata.update(text_chars=chars, page_count=len(pages), content_source=source, source_pdf=url)
    con.execute("BEGIN IMMEDIATE")
    try:
        changed = con.execute(
            "UPDATE library SET text_chars=?, page_count=?, content_source=?, source_pdf=?, page_aligned=1 "
            "WHERE lang=? AND book_id=? AND page_aligned=0 AND ingested_at=?",
            (chars, len(pages), source, url, *key, book["ingested_at"]),
        ).rowcount
        if changed:
            con.execute("DELETE FROM library_pages WHERE lang=? AND book_id=?", key)
            con.executemany("INSERT INTO library_pages (lang, book_id, page_no, text) VALUES (?,?,?,?)",
                            [(*key, n, text) for n, text in enumerate(pages, 1)])
            con.execute("DELETE FROM realign_failures WHERE lang=? AND book_id=?", key)
            # Inside the transaction so that a failed write is retried with the book.
            (page_render.AGENTFS_ROOT / book["text_key"]).write_text("\n\n\f\n\n".join(pages), encoding="utf-8")
            (prefix / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=1), encoding="utf-8")
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return bool(changed)


class Realigner:
    def __init__(self, library_db: str, queue_db: str):
        self.library_db, self.queue_db = library_db, queue_db
        self.stop = threading.Event()
        self.counts: Dict[str, int] = {"aligned": 0, "failed": 0, "retry": 0, "changed": 0}
        self._guard = threading.Lock()

    def candidates(self, limit: Optional[int]) -> List[Dict[str, Any]]:
        con = init_library_db(Path(self.library_db))
        con.row_factory = sqlite3.Row
        con.execute(FAILURES_SCHEMA)
        con.commit()
        rows = con.execute(
            "SELECT * FROM library b WHERE page_aligned=0 AND content_source IN ('archive_djvu', 'pdftotext') AND NOT EXISTS "
            "(SELECT 1 FROM realign_failures f WHERE f.lang=b.lang AND f.book_id=b.book_id) "
            "ORDER BY original_sha256 LIMIT ?", (-1 if limit is None else limit,)).fetchall()
        con.close()
        return [dict(r) for r in rows]

    def one(self, book: Dict[str, Any]) -> None:
        if self.stop.is_set():
            return
        label = f"{book['lang']}/{book['book_id']}"
        started = time.time()
        con = sqlite3.connect(self.library_db, timeout=120)
        try:
            pages, source, url = page_texts(book, page_render.AGENTFS_ROOT / book["original_key"])
            outcome = "aligned" if save(con, book, pages, source, url) else "changed"
            if outcome == "aligned":
                queue = connect_queue(Path(self.queue_db), busy_timeout_ms=120000)
                try:
                    enqueue_index_task(queue, book["lang"], book["book_id"], reason="realign")
                finally:
                    queue.close()
            detail = f"{book['page_count']} -> {len(pages)} pages, {source}"
        except CannotAlign as exc:
            outcome, detail = "failed", str(exc)
            con.execute("INSERT OR REPLACE INTO realign_failures VALUES (?,?,?,?)",
                        (book["lang"], book["book_id"], detail, time.time()))
            con.commit()
        except (OSError, ValueError, SyntaxError, sqlite3.OperationalError, subprocess.TimeoutExpired) as exc:
            if isinstance(exc, ValueError) and "archive XML too large" in str(exc):
                # Deterministic size limit: record once in realign_failures (excluded from
                # future candidates) instead of retrying across 30-minute passes.
                outcome, detail = "failed", f"{type(exc).__name__}: {str(exc)[:160]}"
                con.execute("INSERT OR REPLACE INTO realign_failures VALUES (?,?,?,?)",
                            (book["lang"], book["book_id"], detail, time.time()))
                con.commit()
            else:
                outcome, detail = "retry", f"{type(exc).__name__}: {str(exc)[:160]}"
                if isinstance(exc, urllib.error.HTTPError) and exc.code in (429, 503):
                    self.stop.wait(60)
        finally:
            con.close()
        with self._guard:
            self.counts[outcome] += 1
        log(f"{outcome.upper()} {label} {detail} ({time.time() - started:.0f}s)")

    def run(self, workers: int, limit: Optional[int], passes: int, pause: float) -> int:
        """Transient errors (archive.org is often briefly down) are tried again in later passes."""
        for attempt in range(1, passes + 1):
            books = self.candidates(limit)
            log(f"pass {attempt}: {len(books)} books to align")
            if not books:
                break
            self.counts["retry"] = 0
            with ThreadPoolExecutor(workers) as pool:
                for done, _ in enumerate(pool.map(self.one, books), 1):
                    if done % 100 == 0:
                        log(f"progress {done}/{len(books)} {self.counts}")
            if not self.counts["retry"] or limit is not None or attempt == passes or self.stop.wait(pause):
                break
        log(f"finished {self.counts}")
        return 1 if self.counts["retry"] else 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--library-db", default="/data/maktaba/library.sqlite")
    parser.add_argument("--queue-db", default="/data/maktaba/queue.sqlite")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--limit", type=int, help="align at most this many books, once")
    parser.add_argument("--passes", type=int, default=4)
    parser.add_argument("--pause", type=float, default=1800, help="seconds between passes")
    parser.add_argument("--retry-failed", action="store_true", help="also try books recorded as impossible")
    args = parser.parse_args(argv)
    if args.retry_failed:
        con = init_library_db(Path(args.library_db))
        con.execute("DROP TABLE IF EXISTS realign_failures")
        con.commit()
        con.close()
    job = Realigner(args.library_db, args.queue_db)
    # Finish the books in hand, then exit; the next start continues from there.
    signal.signal(signal.SIGTERM, lambda *_: job.stop.set())
    return job.run(args.workers, args.limit, args.passes, args.pause)


if __name__ == "__main__":
    sys.exit(main())
