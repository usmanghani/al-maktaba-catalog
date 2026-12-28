"""Index of generated searchable PDF copies for the main Maktaba library.

Original PDFs in the library are never modified. Generated PDFs live in S3 under
``searchable-pdfs/<lang>/<safe-book-id>.pdf`` and this small SQLite index records
which books have a completed copy.
"""
from __future__ import annotations

import os
import re
import sqlite3
import time

INDEX_DB = os.environ.get("MAKTABA_SEARCHABLE_DB", "/data/maktaba/searchable.sqlite")


def safe_book_name(book_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(book_id)).strip("-") or "book"


def s3_key(lang: str, book_id: str) -> str:
    return f"searchable-pdfs/{lang}/{safe_book_name(book_id)}.pdf"


def _ensure(con: sqlite3.Connection) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS searchable_pdfs ("
        "lang TEXT NOT NULL, book_id TEXT NOT NULL, s3_key TEXT NOT NULL, "
        "size INTEGER NOT NULL DEFAULT 0, sha256 TEXT NOT NULL DEFAULT '', "
        "built_at REAL NOT NULL, PRIMARY KEY (lang, book_id))"
    )


def register(lang: str, book_id: str, key: str, size: int, sha256: str) -> None:
    con = sqlite3.connect(INDEX_DB, timeout=30)
    try:
        _ensure(con)
        con.execute(
            "INSERT OR REPLACE INTO searchable_pdfs (lang, book_id, s3_key, size, sha256, built_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (lang, book_id, key, int(size), sha256, time.time()),
        )
        con.commit()
    finally:
        con.close()


def get_key(lang: str, book_id: str) -> str:
    try:
        con = sqlite3.connect(f"file:{INDEX_DB}?mode=ro", uri=True, timeout=10)
        try:
            row = con.execute(
                "SELECT s3_key FROM searchable_pdfs WHERE lang=? AND book_id=? AND size>0",
                (lang, book_id),
            ).fetchone()
            return str(row[0]) if row else ""
        finally:
            con.close()
    except sqlite3.Error:
        return ""


def is_available(lang: str, book_id: str) -> bool:
    return bool(get_key(lang, book_id))
