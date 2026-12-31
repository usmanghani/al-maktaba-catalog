#!/usr/bin/env python3
"""Build the Maktaba OCR coverage viewer summary JSON from library.sqlite.

Only scans the ``library`` summary table (18k rows, <2s). Per-page coverage is
loaded on demand by ``/api/ocr-viewer/book`` using the (lang, book_id) index.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sqlite3
import urllib.parse
from pathlib import Path

DEFAULT_LIBRARY = Path(os.environ.get("MAKTABA_LIBRARY_DB", "/data/maktaba/library.sqlite"))
DEFAULT_SEARCHABLE = Path(os.environ.get("MAKTABA_SEARCHABLE_DB", "/data/maktaba/searchable.sqlite"))
DEFAULT_OUT = Path(os.environ.get("MAKTABA_OCR_VIEWER_DATA", "/data/maktaba/ocr-viewer/ocr-data.json"))
SITE_URL = "https://catalog.maktaba.stream"


def _download_url(lang: str, book_id: str, fmt: str) -> str:
    return "/api/download?" + urllib.parse.urlencode({"lang": lang, "id": book_id, "format": fmt})


def _reader_url(lang: str, book_id: str) -> str:
    return "/read?" + urllib.parse.urlencode({"lang": lang, "id": book_id})


def build_data() -> dict:
    lib = sqlite3.connect(f"file:{DEFAULT_LIBRARY}?mode=ro", uri=True, timeout=30)
    lib.row_factory = sqlite3.Row
    books_rows = lib.execute(
        "SELECT lang, book_id, title, author, fann, page_count, text_chars, content_source, "
        "source, original_key, page_aligned FROM library ORDER BY title COLLATE NOCASE"
    ).fetchall()
    lib.close()

    searchable: set[tuple[str, str]] = set()
    if DEFAULT_SEARCHABLE.is_file():
        try:
            sc = sqlite3.connect(f"file:{DEFAULT_SEARCHABLE}?mode=ro", uri=True, timeout=30)
            for lang, book_id in sc.execute("SELECT lang, book_id FROM searchable_pdfs"):
                searchable.add((str(lang), str(book_id)))
            sc.close()
        except sqlite3.Error:
            pass

    rows = []
    for r in books_rows:
        bid = str(r["book_id"])
        lang = str(r["lang"] or "")
        pc = int(r["page_count"] or 0)
        tc = int(r["text_chars"] or 0)
        has_pages = tc > 0
        rows.append({
            "id": bid,
            "title": r["title"] or bid,
            "author": r["author"] or "",
            "lang": lang,
            "fann": r["fann"] or "",
            "page_count": pc,
            "present_pages": pc if has_pages else 0,
            "text_pages": pc if has_pages else 0,
            "text_chars": tc,
            "content_source": r["content_source"] or "",
            "page_aligned": int(r["page_aligned"] or 0),
            "in_library": True,
            "has_pdf": bool(r["original_key"]),
            "details_loaded": False,
            "pdf_url": _download_url(lang, bid, "pdf") if r["original_key"] else "",
            "searchable_pdf_url": _download_url(lang, bid, "searchable_pdf") if (lang, bid) in searchable else "",
            "reader_url": _reader_url(lang, bid),
            "source": r["source"] or "",
            "page_chars": [],
        })
    return {
        "generated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "site_url": SITE_URL,
        "totals": {
            "books": len(rows),
            "books_in_library": len(rows),
            "total_pages": sum(b["page_count"] for b in rows),
            "present_pages": sum(b["page_count"] for b in rows if b["text_chars"] > 0),
            "text_pages": sum(b["page_count"] for b in rows if b["text_chars"] > 0),
            "complete_books": sum(1 for b in rows if b["text_chars"] > 0),
            "partial_books": 0,
            "none_books": sum(1 for b in rows if b["text_chars"] == 0),
        },
        "books": rows,
    }


def book_detail(lang: str, book_id: str) -> dict:
    lib = sqlite3.connect(f"file:{DEFAULT_LIBRARY}?mode=ro", uri=True, timeout=15)
    lib.row_factory = sqlite3.Row
    row = lib.execute("SELECT page_count FROM library WHERE lang=? AND book_id=?", (lang, book_id)).fetchone()
    pc = int(row["page_count"] or 0) if row else 0
    arr: list = [None] * pc if pc > 0 else []
    for p, chars in lib.execute(
        "SELECT page_no, length(text) FROM library_pages WHERE lang=? AND book_id=?",
        (lang, book_id),
    ):
        p = int(p)
        if 1 <= p <= len(arr):
            arr[p - 1] = int(chars or 0)
    lib.close()
    present = sum(1 for x in arr if x is not None)
    text_pages = sum(1 for x in arr if x is not None and x > 0)
    return {
        "lang": lang,
        "id": book_id,
        "page_count": pc,
        "present_pages": present,
        "text_pages": text_pages,
        "details_loaded": True,
        "page_chars": arr,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()
    data = build_data()
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(out)
    print(json.dumps({"generated": data["generated_at"], "books": len(data["books"]), "bytes": out.stat().st_size, "out": str(out)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
