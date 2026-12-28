"""MySQL-backed catalog and library for the alahazratnetwork chat clone.

The upstream site stores its WordPress content in MySQL.  This module keeps the
chat clone's catalog and library in MySQL too (the ``staging_alahazratnetwork``
database on DreamHost), while the full-text search index stays in a local SQLite
FTS5 file for fast queries.

Tables are created by ``deploy/alahazrat-chat/scripts/import_chat_mysql.py``.  The class interfaces
match :class:`maktaba.catalog.Catalog` and :class:`maktaba.library.Library`, so
the rest of the application does not need to know which backend is active.
"""
from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Tuple

from maktaba.catalog import BOOK_FIELDS, _like_escape, _split_pipe, _source_url

try:  # optional at import time; only MySQL deployments need it
    import pymysql  # type: ignore
except Exception:  # pragma: no cover - sqlite deployments never import this module
    pymysql = None  # type: ignore

LIB_COLUMNS = (
    "lang", "book_id", "title", "author", "fann", "maslak", "century",
    "s3_prefix", "original_key", "original_size", "original_sha256", "text_key",
    "text_chars", "page_count", "content_source", "source", "source_page",
    "source_pdf", "ingested_at", "page_aligned", "local_path",
)
CATALOG_SORTS = {
    "downloads": "b.downloads DESC, b.id ASC",
    "title": "b.title ASC, b.downloads DESC, b.id ASC",
    "newest": "CASE WHEN b.year = '' THEN 1 ELSE 0 END ASC, b.year DESC, b.downloads DESC, b.id ASC",
    "oldest": "CASE WHEN b.year = '' THEN 1 ELSE 0 END ASC, b.year ASC, b.downloads DESC, b.id ASC",
    "century": "CASE WHEN b.century IS NULL THEN 1 ELSE 0 END ASC, b.century ASC, b.downloads DESC, b.id ASC",
}


def settings_from_env(prefix: str = "MAKTABA_MYSQL_") -> Dict[str, Any]:
    return {
        "host": os.environ.get(prefix + "HOST", "127.0.0.1"),
        "port": int(os.environ.get(prefix + "PORT") or 3306),
        "user": os.environ.get(prefix + "USER", ""),
        "password": os.environ.get(prefix + "PASSWORD", ""),
        "database": os.environ.get(prefix + "DATABASE", ""),
        "charset": "utf8mb4",
    }


def connect(settings: Dict[str, Any]):
    if pymysql is None:
        raise RuntimeError("pymysql is required for the MySQL backend")
    cfg = dict(settings)
    cfg.setdefault("charset", "utf8mb4")
    cfg.setdefault("connect_timeout", 10)
    cfg.setdefault("read_timeout", 30)
    cfg.setdefault("write_timeout", 30)
    cfg.setdefault("autocommit", True)
    cfg["cursorclass"] = pymysql.cursors.DictCursor
    return pymysql.connect(**cfg)


class MySQLLibrary:
    """Read/write library backed by the ``library`` and ``library_pages`` tables."""

    available = True

    def __init__(self, settings: Dict[str, Any]):
        self.settings = settings

    @contextmanager
    def _conn(self) -> Iterator[Any]:
        con = connect(self.settings)
        try:
            yield con
        finally:
            con.close()

    @staticmethod
    def _book_dict(row: Dict[str, Any]) -> Dict[str, Any]:
        # MySQL returns Decimal/bytes for some types; normalise to plain Python.
        out: Dict[str, Any] = {}
        for key in LIB_COLUMNS:
            value = row.get(key)
            if value is not None and hasattr(value, "as_tuple"):
                value = float(value)
            if isinstance(value, bytes):
                value = value.decode("utf-8", "replace")
            out[key] = value
        return out

    def count(self) -> int:
        try:
            with self._conn() as con, con.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS n FROM library")
                row = cur.fetchone()
                return int(row["n"] if row else 0)
        except Exception:
            return 0

    def keys(self, lang: str) -> set:
        with self._conn() as con, con.cursor() as cur:
            cur.execute("SELECT book_id FROM library WHERE lang=%s", (lang,))
            return {row["book_id"] for row in cur.fetchall()}

    def sources(self, lang: str) -> Dict[str, int]:
        with self._conn() as con, con.cursor() as cur:
            cur.execute(
                "SELECT source, COUNT(*) AS n FROM library WHERE lang=%s AND source<>'' "
                "GROUP BY source ORDER BY n DESC", (lang,))
            return {row["source"]: int(row["n"]) for row in cur.fetchall()}

    def list_books(self, lang: Optional[str] = None, limit: int = 100, offset: int = 0) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        offset = int(offset)
        if offset < 0:
            raise ValueError("offset must be >= 0")
        sql = f"SELECT {', '.join(LIB_COLUMNS)} FROM library"
        params: List[Any] = []
        if lang:
            sql += " WHERE lang=%s"
            params.append(lang)
        sql += " ORDER BY ingested_at DESC, title ASC LIMIT %s OFFSET %s"
        params.extend([limit, offset])
        with self._conn() as con, con.cursor() as cur:
            cur.execute(sql, params)
            return [self._book_dict(row) for row in cur.fetchall()]

    def get_book(self, lang: str, book_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as con, con.cursor() as cur:
            cur.execute(
                f"SELECT {', '.join(LIB_COLUMNS)} FROM library WHERE lang=%s AND book_id=%s",
                (lang, book_id))
            row = cur.fetchone()
        return self._book_dict(row) if row else None

    def iter_books(self) -> List[Dict[str, Any]]:
        """Every book, in a stable order, for building the SQLite search index."""
        with self._conn() as con, con.cursor() as cur:
            cur.execute(f"SELECT {', '.join(LIB_COLUMNS)} FROM library ORDER BY lang, book_id")
            return [self._book_dict(row) for row in cur.fetchall()]

    def iter_pages(self, lang: str, book_id: str) -> List[Tuple[int, str]]:
        with self._conn() as con, con.cursor() as cur:
            cur.execute(
                "SELECT page_no, text FROM library_pages WHERE lang=%s AND book_id=%s ORDER BY page_no",
                (lang, book_id))
            return [(int(row["page_no"]), row["text"] or "") for row in cur.fetchall()]

    def search_meta(self, lang: str, tokens: List[str], limit: int = 5) -> List[Dict[str, Any]]:
        """Fallback title/author search used when the full-text index has no hits."""
        if not tokens:
            return []
        clauses = []
        params: List[Any] = [lang]
        for token in tokens:
            like = "%" + token.lower() + "%"
            clauses.append("(LOWER(title) LIKE %s OR LOWER(COALESCE(author,'')) LIKE %s)")
            params.extend([like, like])
        params.append(max(1, min(int(limit), 100)))
        sql = (f"SELECT {', '.join(LIB_COLUMNS)} FROM library WHERE lang=%s AND "
               + " AND ".join(clauses) + " ORDER BY ingested_at DESC LIMIT %s")
        with self._conn() as con, con.cursor() as cur:
            cur.execute(sql, params)
            return [self._book_dict(row) for row in cur.fetchall()]

    def all_meta(self, lang: str, limit: int = 500) -> List[Dict[str, Any]]:
        with self._conn() as con, con.cursor() as cur:
            cur.execute(
                f"SELECT {', '.join(LIB_COLUMNS)} FROM library WHERE lang=%s "
                "ORDER BY ingested_at DESC LIMIT %s",
                (lang, max(1, min(int(limit), 5000))))
            return [self._book_dict(row) for row in cur.fetchall()]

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
        with self._conn() as con, con.cursor() as cur:
            cur.execute(
                "SELECT text FROM library_pages WHERE lang=%s AND book_id=%s AND page_no=%s",
                (lang, book_id, page))
            row = cur.fetchone()
        s3_prefix = book.get("s3_prefix") or ""
        content_source = book.get("content_source") or ""
        image_available = bool(
            book.get("local_path")
            or (s3_prefix and (book.get("original_key") or content_source in ("vlm_ocr", "ocr")))
        )
        return {
            "book": book,
            "page": page,
            "page_count": page_count,
            "text": (row["text"] if row else "") or "",
            "has_prev": page > 1,
            "has_next": page < page_count,
            "image_available": image_available,
            "image_key": f"{s3_prefix}/pages/page-{page:04d}.jpg" if (image_available and s3_prefix) else None,
        }


class MySQLCatalog:
    """Read view over the catalog tables stored in MySQL."""

    def __init__(self, settings: Dict[str, Any]):
        self.settings = settings

    @contextmanager
    def _conn(self) -> Iterator[Any]:
        con = connect(self.settings)
        try:
            yield con
        finally:
            con.close()

    @staticmethod
    def _book(row: Dict[str, Any]) -> Dict[str, Any]:
        book = {key: row.get(key) for key in BOOK_FIELDS}
        for key, value in list(book.items()):
            if isinstance(value, bytes):
                book[key] = value.decode("utf-8", "replace")
        book["url"] = _source_url(book)
        return book

    @staticmethod
    def _author_record(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        return {
            "display": row.get("display"),
            "maslak": row.get("maslak") or "",
            "death_hijri": row.get("death_hijri"),
            "works": _split_pipe(row.get("works")),
            "variants": _split_pipe(row.get("variants")),
        }

    @staticmethod
    def _query_terms(q: Optional[str]) -> List[str]:
        tokens = re.findall(r"\w+", q or "", re.UNICODE)[:12]
        return tokens

    def _filters(
        self, lang: str, q: Optional[str], fann: Optional[str], maslak: Optional[str],
        century: Optional[Any], source: Optional[str], section: Optional[str],
        author: Optional[str],
    ) -> Tuple[str, List[Any]]:
        clauses = ["b.lang=%s"]
        params: List[Any] = [lang]
        for term in self._query_terms(q):
            like = "%" + term + "%"
            clauses.append("(b.title LIKE %s OR b.alt_title LIKE %s OR b.author LIKE %s OR b.book_id LIKE %s)")
            params.extend([like, like, like, like])
        if fann:
            clauses.append("b.fann=%s")
            params.append(fann)
        if maslak:
            clauses.append("b.maslak=%s")
            params.append("" if maslak in ("none", "None") else maslak)
        if century not in (None, ""):
            if str(century).lower() in ("none", "unknown", "null"):
                clauses.append("b.century IS NULL")
            else:
                try:
                    params.append(int(century))
                except (TypeError, ValueError):
                    raise ValueError("century must be an integer or 'none'")
                clauses.append("b.century=%s")
        if source:
            clauses.append("b.source=%s")
            params.append(source)
        if section:
            clauses.append("EXISTS (SELECT 1 FROM catalog_sections s WHERE s.uid=b.uid AND s.section=%s)")
            params.append(section)
        if author:
            clauses.append("b.author=%s")
            params.append(author)
        return " AND ".join(clauses), params

    def languages(self) -> List[Dict[str, Any]]:
        with self._conn() as con, con.cursor() as cur:
            cur.execute("SELECT lang, label, sort_order, meta_json FROM catalog_languages ORDER BY sort_order, lang")
            langs = cur.fetchall()
            cur.execute("SELECT lang, COUNT(*) AS n FROM catalog_books GROUP BY lang")
            counts = {row["lang"]: int(row["n"]) for row in cur.fetchall()}
        out = []
        for row in langs:
            meta = json.loads(row.get("meta_json") or "{}")
            out.append({
                "code": row["lang"],
                "label": row.get("label") or meta.get("label", row["lang"]),
                "count": counts.get(row["lang"], 0),
                "group_count": meta.get("group_count", counts.get(row["lang"], 0)),
            })
        return out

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
        if sort not in ("relevance",) and sort not in CATALOG_SORTS:
            raise ValueError("invalid sort; expected relevance, " + ", ".join(sorted(CATALOG_SORTS)))
        where, params = self._filters(lang, q, fann, maslak, century, source, section, author)
        order = CATALOG_SORTS["downloads"] if sort == "relevance" else CATALOG_SORTS[sort]
        select = ", ".join("b." + f for f in BOOK_FIELDS)
        with self._conn() as con, con.cursor() as cur:
            cur.execute("SELECT 1 FROM catalog_languages WHERE lang=%s", (lang,))
            if cur.fetchone() is None:
                raise ValueError(f"unknown language: {lang}")
            cur.execute(f"SELECT COUNT(*) AS n FROM catalog_books b WHERE {where}", params)
            total = int((cur.fetchone() or {}).get("n") or 0)
            cur.execute(
                f"SELECT {select} FROM catalog_books b WHERE {where} ORDER BY {order} LIMIT %s OFFSET %s",
                params + [limit, offset])
            rows = cur.fetchall()
        return {
            "lang": lang, "total": total, "limit": limit, "offset": offset, "sort": sort,
            "books": [self._book(row) for row in rows],
        }

    def get_book(self, lang: str, book_id: str) -> Optional[Dict[str, Any]]:
        select = ", ".join("b." + f for f in BOOK_FIELDS)
        with self._conn() as con, con.cursor() as cur:
            cur.execute(
                f"SELECT {select} FROM catalog_books b WHERE b.lang=%s AND b.book_id=%s",
                (lang, book_id))
            row = cur.fetchone()
            if row is None:
                return None
            book = self._book(row)
            cur.execute(
                "SELECT display, maslak, death_hijri, works, variants FROM catalog_authors WHERE display=%s",
                (book["author"],))
            book["author_info"] = self._author_record(cur.fetchone())
            copies: List[Dict[str, Any]] = []
            if book.get("work_key"):
                cur.execute(
                    f"SELECT {select} FROM catalog_books b "
                    "WHERE b.lang=%s AND b.work_key=%s AND b.uid<>%s "
                    "ORDER BY b.downloads DESC, b.id ASC LIMIT 25",
                    (lang, book["work_key"], book["uid"]))
                copies = [self._book(r) for r in cur.fetchall()]
        book["copies"] = copies
        return book

    def stats(self) -> Dict[str, Any]:
        with self._conn() as con, con.cursor() as cur:
            cur.execute("SELECT k, v FROM catalog_meta")
            meta = {row["k"]: row["v"] for row in cur.fetchall()}
            cur.execute("SELECT lang, label, sort_order, meta_json FROM catalog_languages ORDER BY sort_order, lang")
            rows = cur.fetchall()
            cur.execute("SELECT lang, COUNT(*) AS n FROM catalog_books GROUP BY lang")
            counts = {row["lang"]: int(row["n"]) for row in cur.fetchall()}
            cur.execute("SELECT COUNT(*) AS n FROM catalog_authors")
            authors_curated = int(cur.fetchone()["n"])
        languages: Dict[str, Any] = {}
        order: List[str] = []
        for row in rows:
            meta_lang = json.loads(row.get("meta_json") or "{}")
            meta_lang["label"] = row.get("label") or meta_lang.get("label", row["lang"])
            meta_lang["count"] = counts.get(row["lang"], 0)
            languages[row["lang"]] = meta_lang
            order.append(row["lang"])
        return {
            "updated": meta.get("updated", ""),
            "built_at": meta.get("built_at", ""),
            "source_url": meta.get("source_url", ""),
            "attribution": meta.get("attribution", ""),
            "authors_curated": authors_curated,
            "total_books": sum(counts.values()),
            "language_order": order,
            "languages": languages,
        }

    def filters(self, lang: str = "ur") -> Dict[str, Any]:
        with self._conn() as con, con.cursor() as cur:
            cur.execute("SELECT 1 FROM catalog_languages WHERE lang=%s", (lang,))
            if cur.fetchone() is None:
                raise ValueError(f"unknown language: {lang}")

            def grouped(column: str) -> List[Dict[str, Any]]:
                cur.execute(
                    f"SELECT {column} AS k, COUNT(*) AS n FROM catalog_books WHERE lang=%s "
                    f"GROUP BY {column} ORDER BY n DESC, k ASC", (lang,))
                return [{"key": row["k"], "count": int(row["n"])} for row in cur.fetchall()]

            fann = grouped("fann")
            for item in fann:
                if item["key"] == "":
                    item["key"] = "other"
            maslak = grouped("maslak")
            for item in maslak:
                if item["key"] == "":
                    item["key"] = "none"
            cur.execute(
                "SELECT century AS c, COUNT(*) AS n FROM catalog_books "
                "WHERE lang=%s AND century IS NOT NULL GROUP BY century ORDER BY century ASC", (lang,))
            centuries = [{"key": str(row["c"]), "count": int(row["n"])} for row in cur.fetchall()]
            cur.execute("SELECT COUNT(*) AS n FROM catalog_books WHERE lang=%s AND century IS NULL", (lang,))
            unknown = int(cur.fetchone()["n"])
            sources = grouped("source")
            cur.execute(
                "SELECT section AS k, COUNT(*) AS n FROM catalog_sections WHERE lang=%s "
                "GROUP BY section ORDER BY section ASC", (lang,))
            sections = [{"key": row["k"], "count": int(row["n"])} for row in cur.fetchall()]
        return {
            "lang": lang, "fann": fann, "maslak": maslak, "century": centuries,
            "century_unknown": unknown, "source": sources, "sections": sections,
        }

    def authors(self, lang: str = "ur", q: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            raise ValueError("limit must be an integer")
        if limit < 1 or limit > 500:
            raise ValueError("limit must be between 1 and 500")
        sql = (
            "SELECT b.author AS author, COUNT(*) AS count, a.maslak AS maslak, "
            "a.death_hijri AS death_hijri, a.works AS works, a.variants AS variants "
            "FROM catalog_books b LEFT JOIN catalog_authors a ON a.display=b.author "
            "WHERE b.lang=%s AND b.author<>''"
        )
        params: List[Any] = [lang]
        if q:
            like = "%" + _like_escape(q) + "%"
            sql += " AND (b.author LIKE %s OR a.variants LIKE %s)"
            params.extend([like, like])
        sql += (" GROUP BY b.author, a.maslak, a.death_hijri, a.works, a.variants "
                "ORDER BY count DESC, b.author ASC LIMIT %s")
        params.append(limit)
        with self._conn() as con, con.cursor() as cur:
            cur.execute("SELECT 1 FROM catalog_languages WHERE lang=%s", (lang,))
            if cur.fetchone() is None:
                raise ValueError(f"unknown language: {lang}")
            cur.execute(sql, params)
            rows = cur.fetchall()
        return [
            {
                "author": row["author"],
                "count": int(row["count"]),
                "maslak": row.get("maslak") or "",
                "death_hijri": row.get("death_hijri"),
                "works": _split_pipe(row.get("works")),
                "variants": _split_pipe(row.get("variants")),
            }
            for row in rows
        ]

    def get_author(self, name: str, lang: str = "ur", limit: int = 100, offset: int = 0) -> Optional[Dict[str, Any]]:
        try:
            limit = int(limit)
            offset = int(offset)
        except (TypeError, ValueError):
            raise ValueError("limit and offset must be integers")
        if limit < 1 or limit > 200:
            raise ValueError("limit must be between 1 and 200")
        if offset < 0:
            raise ValueError("offset must be >= 0")
        with self._conn() as con, con.cursor() as cur:
            cur.execute("SELECT 1 FROM catalog_languages WHERE lang=%s", (lang,))
            if cur.fetchone() is None:
                raise ValueError(f"unknown language: {lang}")
            cur.execute(
                "SELECT display, maslak, death_hijri, works, variants FROM catalog_authors WHERE display=%s",
                (name,))
            row = cur.fetchone()
            if row is None:
                like = "%|" + _like_escape(name) + "|%"
                cur.execute(
                    "SELECT display, maslak, death_hijri, works, variants FROM catalog_authors "
                    "WHERE CONCAT('|', variants, '|') LIKE %s LIMIT 1", (like,))
                row = cur.fetchone()
            display = row["display"] if row is not None else name
            cur.execute(
                "SELECT COUNT(*) AS n FROM catalog_books WHERE lang=%s AND author=%s",
                (lang, display))
            book_count = int(cur.fetchone()["n"])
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
                lang=lang, author=display, sort="downloads", limit=limit, offset=offset)["books"]
        else:
            result["books"] = []
        return result
