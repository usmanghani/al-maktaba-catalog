#!/usr/bin/env python3
"""Apply OCR-synced library rows/pages (JSONL.gz) to the chat clone's MySQL DB."""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from maktaba.mysql_store import MySQLLibrary, connect, settings_from_env  # noqa: E402
from maktaba.search import build_from_library  # noqa: E402


def rows(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                yield json.loads(line)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    args = ap.parse_args()
    d = Path(args.dir)
    settings = settings_from_env()
    con = connect(settings)
    con.autocommit(False)
    applied_books = []
    with con.cursor() as cur:
        nrows = 0
        for r in rows(d / "library.jsonl.gz"):
            applied_books.append(r["book_id"])
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            cur.execute(
                "INSERT INTO library (lang,book_id,title,author,fann,maslak,century,s3_prefix,original_key,"
                "original_size,original_sha256,text_key,text_chars,page_count,content_source,source,source_page,"
                "source_pdf,ingested_at,page_aligned) VALUES "
                "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON DUPLICATE KEY UPDATE title=VALUES(title), author=VALUES(author), fann=VALUES(fann), "
                "maslak=VALUES(maslak), century=VALUES(century), s3_prefix=VALUES(s3_prefix), "
                "original_key=VALUES(original_key), original_size=VALUES(original_size), "
                "original_sha256=VALUES(original_sha256), text_key=VALUES(text_key), "
                "text_chars=VALUES(text_chars), page_count=VALUES(page_count), "
                "content_source=VALUES(content_source), source=VALUES(source), source_page=VALUES(source_page), "
                "source_pdf=VALUES(source_pdf), ingested_at=VALUES(ingested_at), page_aligned=VALUES(page_aligned)",
                (r["lang"], r["book_id"], r.get("title") or "", r.get("author") or "", r.get("fann") or "",
                 r.get("maslak") or "", r.get("century"), r.get("s3_prefix") or "", r.get("original_key") or "",
                 int(r.get("original_size") or 0), r.get("original_sha256") or "", r.get("text_key") or "",
                 int(r.get("text_chars") or 0), int(r.get("page_count") or 0), r.get("content_source") or "",
                 r.get("source") or "", r.get("source_page") or "", r.get("source_pdf") or "",
                 r.get("ingested_at") or now, int(r.get("page_aligned") or 0)))
            cur.execute("DELETE FROM library_pages WHERE lang=%s AND book_id=%s", (r["lang"], r["book_id"]))
            nrows += 1
        npages = 0
        batch = []
        for p in rows(d / "library_pages.jsonl.gz"):
            batch.append((p["lang"], p["book_id"], int(p["page_no"]), p.get("text") or ""))
            npages += 1
            if len(batch) >= 1000:
                cur.executemany("INSERT INTO library_pages (lang,book_id,page_no,text) VALUES (%s,%s,%s,%s)", batch)
                batch = []
        if batch:
            cur.executemany("INSERT INTO library_pages (lang,book_id,page_no,text) VALUES (%s,%s,%s,%s)", batch)
    con.commit()
    con.close()
    print(f"applied {nrows} books, {npages} pages", flush=True)
    index_db = os.environ.get("MAKTABA_SEARCH_INDEX", "/home/wp_n7efp3/alahazrat-chat-data/search.sqlite")
    lib = MySQLLibrary(settings)
    print("search rebuild:", build_from_library(lib, index_db, progress=False, rebuild=True), flush=True)
    pdf_gen = Path(__file__).with_name("build_searchable_pdf.py")
    if pdf_gen.is_file() and applied_books:
        import subprocess
        for bid in applied_books:
            try:
                r = subprocess.run([sys.executable, str(pdf_gen), "--book-id", bid],
                                   capture_output=True, text=True, timeout=1800)
                print("searchable pdf:", (r.stdout or r.stderr).strip()[-500:], flush=True)
            except Exception as exc:
                print("searchable pdf failed:", bid, type(exc).__name__, exc, flush=True)
    try:
        import subprocess
        gen = Path(__file__).with_name("build_ocr_viewer.py")
        if gen.is_file():
            r = subprocess.run([sys.executable, str(gen)], capture_output=True, text=True, timeout=120)
            print("viewer:", r.stdout.strip()[-400:] or r.stderr.strip()[-400:], flush=True)
    except Exception as exc:
        print("viewer refresh failed:", type(exc).__name__, exc, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
