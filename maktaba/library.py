"""Read-only access to the ingested library (extracted book text + S3 metadata)."""

from __future__ import annotations

import os
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

LIB_FIELDS = (
    "lang",
    "book_id",
    "title",
    "author",
    "fann",
    "maslak",
    "century",
    "s3_prefix",
    "original_key",
    "original_size",
    "original_sha256",
    "text_key",
    "text_chars",
    "page_count",
    "content_source",
    "source",
    "source_page",
    "source_pdf",
    "ingested_at",
)

META_FIELDS = (
    "lang",
    "book_id",
    "title",
    "author",
    "fann",
    "maslak",
    "century",
    "s3_prefix",
    "original_key",
    "original_size",
    "text_key",
    "text_chars",
    "page_count",
    "content_source",
    "source",
    "source_page",
)


def _fts_query(text: str) -> str:
    """Build a safe FTS5 prefix query, keeping combining marks in each token.

    Python's ``\\w`` drops Indic/Arabic combining marks, which split words like
    Devanagari "कुरआन" into tiny prefix tokens and can make FTS5 snippet() very slow.
    """
    tokens = []
    for part in re.findall(r"[^\s\"'()*:^]+", text or "", re.UNICODE):
        cleaned = "".join(
            ch for ch in part
            if ch.isalnum() or unicodedata.category(ch).startswith("M") or ch in "\u200c\u200d"
        )
        if cleaned:
            tokens.append(cleaned)
    return " ".join('"' + token.replace('"', '""') + '"*' for token in tokens[:12])


class Library:
    """Query the local library.sqlite built by ingest_library.py."""

    def __init__(self, db_path: str):
        self.db_path = str(db_path)
        self.available = os.path.exists(self.db_path)
        self._uri = Path(self.db_path).resolve().as_uri() + "?mode=ro" if self.available else ""

    def _connect(self) -> sqlite3.Connection:
        if not self.available:
            raise FileNotFoundError(self.db_path)
        con = sqlite3.connect(self._uri, uri=True, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=30000")
        con.execute("PRAGMA query_only = ON")
        return con

    def count(self) -> int:
        if not self.available:
            return 0
        try:
            with self._connect() as con:
                return con.execute("SELECT COUNT(*) FROM library").fetchone()[0]
        except sqlite3.Error:
            return 0

    def keys(self, lang: str) -> set:
        if not self.available:
            return set()
        with self._connect() as con:
            return {row[0] for row in con.execute("SELECT book_id FROM library WHERE lang = ?", (lang,))}

    def list_books(self, lang: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        if not self.available:
            return []
        limit = max(1, min(int(limit), 500))
        sql = f"SELECT {', '.join(META_FIELDS)} FROM library"
        params: List[Any] = []
        if lang:
            sql += " WHERE lang = ?"
            params.append(lang)
        sql += " ORDER BY ingested_at DESC, title ASC LIMIT ?"
        params.append(limit)
        with self._connect() as con:
            rows = con.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def get_book(self, lang: str, book_id: str) -> Optional[Dict[str, Any]]:
        if not self.available:
            return None
        with self._connect() as con:
            row = con.execute(
                f"SELECT {', '.join(META_FIELDS)} FROM library WHERE lang = ? AND book_id = ?",
                (lang, book_id),
            ).fetchone()
        return dict(row) if row else None

    def get_page(self, lang: str, book_id: str, page: int = 1) -> Optional[Dict[str, Any]]:
        book = self.get_book(lang, book_id)
        if not book:
            return None
        page_count = int(book.get("page_count") or 0)
        if page_count < 1:
            return None
        try:
            page = int(page)
        except (TypeError, ValueError):
            raise ValueError("page must be an integer")
        if page < 1 or page > page_count:
            raise ValueError(f"page must be between 1 and {page_count}")
        with self._connect() as con:
            row = con.execute(
                "SELECT text FROM library_pages WHERE lang = ? AND book_id = ? AND page_no = ?",
                (lang, book_id, page),
            ).fetchone()
        return {
            "book": book,
            "page": page,
            "page_count": page_count,
            "text": row["text"] if row else "",
            "has_prev": page > 1,
            "has_next": page < page_count,
        }

    def search_in_book(self, lang: str, book_id: str, q: str, limit: int = 50) -> Dict[str, Any]:
        book = self.get_book(lang, book_id)
        if not book:
            return {"total": 0, "matches": []}
        query = (q or "").strip()
        if not query:
            raise ValueError("missing search query q")
        limit = max(1, min(int(limit), 200))
        pattern = re.compile(re.escape(query), re.IGNORECASE | re.UNICODE)
        matches: List[Dict[str, Any]] = []
        with self._connect() as con:
            rows = con.execute(
                "SELECT page_no, text FROM library_pages WHERE lang = ? AND book_id = ? ORDER BY page_no",
                (lang, book_id),
            ).fetchall()
        for row in rows:
            text = row["text"] or ""
            for m in pattern.finditer(text):
                start = max(0, m.start() - 60)
                end = min(len(text), m.end() + 90)
                snippet = re.sub(r"\s+", " ", text[start:end]).strip()
                matches.append({"page": row["page_no"], "snippet": snippet})
                if len(matches) >= limit:
                    break
            if len(matches) >= limit:
                break
        return {"total": len(matches), "matches": matches, "page_count": book.get("page_count")}

    def search(self, q: str, lang: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
        if not self.available:
            return []
        fq = _fts_query(q)
        if not fq:
            return []
        limit = max(1, min(int(limit), 100))
        with self._connect() as con:
            sql = (
                "SELECT f.lang AS lang, f.book_id AS book_id, f.title AS title, f.author AS author, "
                "f.fann AS fann, f.maslak AS maslak, f.century AS century, "
                "snippet(f.library_fts, 7, '⟦', '⟧', '…', 16) AS snippet "
                "FROM library_fts f WHERE library_fts MATCH ?"
            )
            params: List[Any] = [fq]
            if lang:
                sql += " AND f.lang = ?"
                params.append(lang)
            sql += " ORDER BY bm25(library_fts), f.title LIMIT ?"
            params.append(limit)
            rows = con.execute(sql, params).fetchall()
        return [dict(row) for row in rows]
