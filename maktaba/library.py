"""Read-only access to the ingested library (extracted book text + S3 metadata)."""

from __future__ import annotations

import os
import sqlite3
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
    "source_pdf",
)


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

    def sources(self, lang: str) -> Dict[str, int]:
        """Readable book count per source, largest first."""
        with self._connect() as con:
            return dict(con.execute(
                "SELECT source, COUNT(*) FROM library WHERE lang=? AND source<>'' GROUP BY source ORDER BY 2 DESC", (lang,)).fetchall())

    def list_books(self, lang: Optional[str] = None, limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
        if not self.available:
            return []
        limit = max(1, min(int(limit), 500))
        offset = int(offset)
        if offset < 0:
            raise ValueError("offset must be >= 0")
        sql = f"SELECT {', '.join(META_FIELDS)} FROM library"
        params: List[Any] = []
        if lang:
            sql += " WHERE lang = ?"
            params.append(lang)
        sql += " ORDER BY ingested_at DESC, title ASC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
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

    def iter_pages(self, lang: str, book_id: str) -> List[tuple]:
        """Non-empty page rows as (page_no, text), backend-neutral."""
        if not self.available:
            return []
        with self._connect() as con:
            return [(int(row["page_no"]), row["text"] or "") for row in con.execute(
                "SELECT page_no, text FROM library_pages WHERE lang = ? AND book_id = ? ORDER BY page_no",
                (lang, book_id))]

    def search_meta(self, lang: str, tokens: List[str], limit: int = 5) -> List[Dict[str, Any]]:
        """Fallback title/author search used when the full-text index has no hits."""
        if not self.available or not tokens:
            return []
        where = " AND ".join("(lower(title) LIKE ? OR lower(coalesce(author,'')) LIKE ?)" for _ in tokens)
        params: List[Any] = [lang]
        for token in tokens:
            like = f"%{token.lower()}%"
            params.extend([like, like])
        sql = f"SELECT {', '.join(META_FIELDS)} FROM library WHERE lang = ? AND {where} " \
              "ORDER BY ingested_at DESC LIMIT ?"
        params.append(max(1, min(int(limit), 100)))
        with self._connect() as con:
            return [dict(row) for row in con.execute(sql, params)]

    def all_meta(self, lang: str, limit: int = 500) -> List[Dict[str, Any]]:
        if not self.available:
            return []
        with self._connect() as con:
            return [dict(row) for row in con.execute(
                f"SELECT {', '.join(META_FIELDS)} FROM library WHERE lang = ? ORDER BY ingested_at DESC LIMIT ?",
                (lang, max(1, min(int(limit), 5000))))]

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
        content_source = book.get("content_source") or ""
        s3_prefix = book.get("s3_prefix") or ""
        # All archived books have a PDF in S3; non-OCR page images are rendered
        # lazily by /api/page-image and cached under the same pages/ prefix.
        image_available = bool(s3_prefix and (book.get("original_key") or content_source in ("vlm_ocr", "ocr")))
        image_key = f"{s3_prefix}/pages/page-{page:04d}.jpg" if image_available else None
        return {
            "book": book,
            "page": page,
            "page_count": page_count,
            "text": row["text"] if row else "",
            "has_prev": page > 1,
            "has_next": page < page_count,
            "image_available": image_available,
            "image_key": image_key,
        }
