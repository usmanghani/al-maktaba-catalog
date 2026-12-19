"""Read-only query layer for the Al-Maktaba catalog SQLite database."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

BOOK_FIELDS = (
    "uid",
    "lang",
    "book_id",
    "title",
    "author",
    "fann",
    "maslak",
    "century",
    "work_key",
    "downloads",
    "year",
    "source",
    "alt_title",
    "source_label",
    "channel_title",
    "size",
    "page",
    "pdf",
    "cover",
    "reader",
)

_SELECT_BOOK = ", ".join("b." + field for field in BOOK_FIELDS)

SORTS = {
    "downloads": "b.downloads DESC, b.id ASC",
    "title": "b.title COLLATE NOCASE ASC, b.downloads DESC, b.id ASC",
    "newest": "CASE WHEN b.year = '' THEN 1 ELSE 0 END ASC, b.year DESC, b.downloads DESC, b.id ASC",
    "oldest": "CASE WHEN b.year = '' THEN 1 ELSE 0 END ASC, b.year ASC, b.downloads DESC, b.id ASC",
    "century": "CASE WHEN b.century IS NULL THEN 1 ELSE 0 END ASC, b.century ASC, b.downloads DESC, b.id ASC",
}


def fts_query(text: str) -> str:
    """Build a safe FTS5 prefix query from free text."""
    if not text:
        return ""
    tokens = re.findall(r"\w+", text, re.UNICODE)
    # Cap token count to keep very long queries cheap.
    return " ".join('"' + token + '"*' for token in tokens[:12])


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _split_pipe(value: Optional[str]) -> List[str]:
    if not value:
        return []
    return [part.strip() for part in str(value).split("|") if part.strip()]


def _source_url(book: Dict[str, Any]) -> str:
    url = book.get("page") or ""
    if url:
        return url
    source = book.get("source") or ""
    book_id = book.get("book_id") or ""
    if source == "telegram":
        target = book_id[3:] if book_id.startswith("tg:") else book_id
        return ("https://t.me/" + target) if target else ""
    if source in ("archive", "idara", "archivefile"):
        ident = book_id.split(":", 1)[1] if source == "archivefile" and ":" in book_id else book_id
        return ("https://archive.org/details/" + ident) if ident else ""
    return ""


class Catalog:
    """A read-only view over a catalog.sqlite produced by build_catalog.py."""

    def __init__(self, db_path: str):
        self.db_path = str(db_path)
        if not os.path.exists(self.db_path):
            raise FileNotFoundError(f"catalog database not found: {self.db_path}")
        self._uri = Path(self.db_path).resolve().as_uri() + "?mode=ro"

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self._uri, uri=True, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only = ON")
        return con

    # ---- helpers ---------------------------------------------------------
    def languages(self) -> List[Dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT lang, label, sort_order, meta_json FROM languages ORDER BY sort_order, lang"
            ).fetchall()
            counts = dict(con.execute("SELECT lang, COUNT(*) FROM books GROUP BY lang"))
        out = []
        for row in rows:
            meta = json.loads(row["meta_json"] or "{}")
            out.append(
                {
                    "code": row["lang"],
                    "label": row["label"] or meta.get("label", row["lang"]),
                    "count": counts.get(row["lang"], 0),
                    "group_count": meta.get("group_count", counts.get(row["lang"], 0)),
                }
            )
        return out

    def _book(self, row: sqlite3.Row) -> Dict[str, Any]:
        book = {key: row[key] for key in BOOK_FIELDS}
        book["url"] = _source_url(book)
        return book

    @staticmethod
    def _author_record(row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        return {
            "display": row["display"],
            "maslak": row["maslak"] or "",
            "death_hijri": row["death_hijri"],
            "works": _split_pipe(row["works"]),
            "variants": _split_pipe(row["variants"]),
        }

    def _build_filters(
        self,
        lang: str,
        q: Optional[str] = None,
        fann: Optional[str] = None,
        maslak: Optional[str] = None,
        century: Optional[Any] = None,
        source: Optional[str] = None,
        section: Optional[str] = None,
        author: Optional[str] = None,
    ) -> Tuple[str, List[Any], str]:
        clauses = ["b.lang = ?"]
        params: List[Any] = [lang]
        from_sql = "books b"
        fq = fts_query(q or "")
        if fq:
            # CROSS JOIN prevents SQLite from scanning books before the FTS lookup.
            from_sql = "books_fts CROSS JOIN books b ON b.id = books_fts.rowid"
            clauses.append("books_fts MATCH ?")
            params.append(fq)
        if fann:
            clauses.append("b.fann = ?")
            params.append(fann)
        if maslak:
            clauses.append("b.maslak = ?")
            params.append("" if maslak in ("none", "None") else maslak)
        if century not in (None, ""):
            if str(century).lower() in ("none", "unknown", "null"):
                clauses.append("b.century IS NULL")
            else:
                try:
                    params.append(int(century))
                except (TypeError, ValueError):
                    raise ValueError("century must be an integer or 'none'")
                clauses.append("b.century = ?")
        if source:
            clauses.append("b.source = ?")
            params.append(source)
        if section:
            clauses.append(
                "EXISTS (SELECT 1 FROM sections s WHERE s.uid = b.uid AND s.section = ?)"
            )
            params.append(section)
        if author:
            clauses.append("b.author = ?")
            params.append(author)
        return " AND ".join(clauses), params, from_sql

    # ---- queries ---------------------------------------------------------
    def search(
        self,
        lang: str = "ur",
        q: Optional[str] = None,
        fann: Optional[str] = None,
        maslak: Optional[str] = None,
        century: Optional[Any] = None,
        source: Optional[str] = None,
        section: Optional[str] = None,
        author: Optional[str] = None,
        sort: str = "relevance",
        limit: int = 30,
        offset: int = 0,
    ) -> Dict[str, Any]:
        try:
            limit = int(limit)
            offset = int(offset)
        except (TypeError, ValueError):
            raise ValueError("limit and offset must be integers")
        if limit < 1 or limit > 200:
            raise ValueError("limit must be between 1 and 200")
        if offset < 0:
            raise ValueError("offset must be >= 0")
        if sort not in ("relevance",) and sort not in SORTS:
            raise ValueError("invalid sort; expected relevance, " + ", ".join(sorted(SORTS)))

        where, params, from_sql = self._build_filters(
            lang, q, fann, maslak, century, source, section, author
        )
        fq = fts_query(q or "")
        if sort == "relevance":
            order = "bm25(books_fts) ASC, b.downloads DESC, b.id ASC" if fq else SORTS["downloads"]
        else:
            order = SORTS[sort]

        with self._connect() as con:
            if not con.execute("SELECT 1 FROM languages WHERE lang = ?", (lang,)).fetchone():
                raise ValueError(f"unknown language: {lang}")
            total = con.execute(
                f"SELECT COUNT(*) FROM {from_sql} WHERE {where}", params
            ).fetchone()[0]
            rows = con.execute(
                f"SELECT {_SELECT_BOOK} FROM {from_sql} WHERE {where} "
                f"ORDER BY {order} LIMIT ? OFFSET ?",
                params + [limit, offset],
            ).fetchall()
        return {
            "lang": lang,
            "total": total,
            "limit": limit,
            "offset": offset,
            "sort": sort,
            "books": [self._book(row) for row in rows],
        }

    def get_book(self, lang: str, book_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as con:
            row = con.execute(
                f"SELECT {_SELECT_BOOK} FROM books b WHERE b.lang = ? AND b.book_id = ?",
                (lang, book_id),
            ).fetchone()
            if row is None:
                return None
            book = self._book(row)
            author_row = con.execute(
                "SELECT display, maslak, death_hijri, works, variants FROM authors WHERE display = ?",
                (book["author"],),
            ).fetchone()
            book["author_info"] = self._author_record(author_row)
            copies: List[Dict[str, Any]] = []
            if book["work_key"]:
                copy_rows = con.execute(
                    f"SELECT {_SELECT_BOOK} FROM books b "
                    "WHERE b.lang = ? AND b.work_key = ? AND b.uid != ? "
                    "ORDER BY b.downloads DESC, b.id ASC LIMIT 25",
                    (lang, book["work_key"], book["uid"]),
                ).fetchall()
                copies = [self._book(r) for r in copy_rows]
        book["copies"] = copies
        return book

    def stats(self) -> Dict[str, Any]:
        with self._connect() as con:
            meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
            rows = con.execute(
                "SELECT lang, label, sort_order, meta_json FROM languages ORDER BY sort_order, lang"
            ).fetchall()
            counts = dict(con.execute("SELECT lang, COUNT(*) FROM books GROUP BY lang"))
        languages: Dict[str, Any] = {}
        order: List[str] = []
        for row in rows:
            meta_lang = json.loads(row["meta_json"] or "{}")
            meta_lang["label"] = row["label"] or meta_lang.get("label", row["lang"])
            meta_lang["count"] = counts.get(row["lang"], 0)
            languages[row["lang"]] = meta_lang
            order.append(row["lang"])
        with self._connect() as con:
            authors_curated = con.execute("SELECT COUNT(*) FROM authors").fetchone()[0]
        total = sum(counts.values())
        return {
            "updated": meta.get("updated", ""),
            "built_at": meta.get("built_at", ""),
            "source_url": meta.get("source_url", ""),
            "attribution": meta.get("attribution", ""),
            "authors_curated": authors_curated,
            "total_books": total,
            "language_order": order,
            "languages": languages,
        }

    def filters(self, lang: str = "ur") -> Dict[str, Any]:
        with self._connect() as con:
            if not con.execute("SELECT 1 FROM languages WHERE lang = ?", (lang,)).fetchone():
                raise ValueError(f"unknown language: {lang}")

            def grouped(column: str) -> List[Dict[str, Any]]:
                rows = con.execute(
                    f"SELECT {column} AS k, COUNT(*) AS n FROM books "
                    "WHERE lang = ? GROUP BY k ORDER BY n DESC, k ASC",
                    (lang,),
                ).fetchall()
                return [{"key": row["k"], "count": row["n"]} for row in rows]

            fann = grouped("fann")
            for item in fann:
                if item["key"] == "":
                    item["key"] = "other"
            maslak = grouped("maslak")
            for item in maslak:
                if item["key"] == "":
                    item["key"] = "none"

            centuries = con.execute(
                "SELECT century AS c, COUNT(*) AS n FROM books "
                "WHERE lang = ? AND century IS NOT NULL GROUP BY c ORDER BY c ASC",
                (lang,),
            ).fetchall()
            unknown = con.execute(
                "SELECT COUNT(*) FROM books WHERE lang = ? AND century IS NULL", (lang,)
            ).fetchone()[0]
            sources = grouped("source")
            sections = con.execute(
                "SELECT section AS k, COUNT(*) AS n FROM sections WHERE lang = ? "
                "GROUP BY section ORDER BY section ASC",
                (lang,),
            ).fetchall()

        return {
            "lang": lang,
            "fann": fann,
            "maslak": maslak,
            "century": [{"key": str(row["c"]), "count": row["n"]} for row in centuries],
            "century_unknown": unknown,
            "source": sources,
            "sections": [{"key": row["k"], "count": row["n"]} for row in sections],
        }

    def authors(self, lang: str = "ur", q: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            raise ValueError("limit must be an integer")
        if limit < 1 or limit > 500:
            raise ValueError("limit must be between 1 and 500")
        with self._connect() as con:
            if not con.execute("SELECT 1 FROM languages WHERE lang = ?", (lang,)).fetchone():
                raise ValueError(f"unknown language: {lang}")
            sql = (
                "SELECT b.author AS author, COUNT(*) AS count, a.maslak AS maslak, "
                "a.death_hijri AS death_hijri, a.works AS works, a.variants AS variants "
                "FROM books b LEFT JOIN authors a ON a.display = b.author "
                "WHERE b.lang = ? AND b.author != ''"
            )
            params: List[Any] = [lang]
            if q:
                like = "%" + _like_escape(q) + "%"
                sql += " AND (b.author LIKE ? ESCAPE '\\' OR a.variants LIKE ? ESCAPE '\\')"
                params.extend([like, like])
            sql += " GROUP BY b.author ORDER BY count DESC, b.author ASC LIMIT ?"
            params.append(limit)
            rows = con.execute(sql, params).fetchall()
        return [
            {
                "author": row["author"],
                "count": row["count"],
                "maslak": row["maslak"] or "",
                "death_hijri": row["death_hijri"],
                "works": _split_pipe(row["works"]),
                "variants": _split_pipe(row["variants"]),
            }
            for row in rows
        ]

    def get_author(
        self,
        name: str,
        lang: str = "ur",
        limit: int = 100,
        offset: int = 0,
    ) -> Optional[Dict[str, Any]]:
        try:
            limit = int(limit)
            offset = int(offset)
        except (TypeError, ValueError):
            raise ValueError("limit and offset must be integers")
        if limit < 1 or limit > 200:
            raise ValueError("limit must be between 1 and 200")
        if offset < 0:
            raise ValueError("offset must be >= 0")
        with self._connect() as con:
            if not con.execute("SELECT 1 FROM languages WHERE lang = ?", (lang,)).fetchone():
                raise ValueError(f"unknown language: {lang}")
            row = con.execute(
                "SELECT display, maslak, death_hijri, works, variants FROM authors WHERE display = ?",
                (name,),
            ).fetchone()
            if row is None:
                row = con.execute(
                    "SELECT display, maslak, death_hijri, works, variants FROM authors "
                    "WHERE '|' || variants || '|' LIKE ? ESCAPE '\\' LIMIT 1",
                    ("%|" + _like_escape(name) + "|%",),
                ).fetchone()
            display = row["display"] if row is not None else name
            count_row = con.execute(
                "SELECT COUNT(*) FROM books WHERE lang = ? AND author = ?", (lang, display)
            ).fetchone()
            book_count = count_row[0] if count_row else 0
            if row is None and book_count == 0:
                return None
            info = self._author_record(row)
            result: Dict[str, Any] = {
                "author": display,
                "maslak": info["maslak"] if info else "",
                "death_hijri": info["death_hijri"] if info else None,
                "works": info["works"] if info else [],
                "variants": info["variants"] if info else [],
                "lang": lang,
                "total": self.search(lang=lang, author=display, limit=1, offset=0)["total"],
                "limit": limit,
                "offset": offset,
            }
        if book_count:
            result["books"] = self.search(
                lang=lang, author=display, sort="downloads", limit=limit, offset=offset
            )["books"]
        else:
            result["books"] = []
        return result
