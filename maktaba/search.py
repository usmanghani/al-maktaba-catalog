"""Library-wide full-text search over the text of every archived book.

The index is ``search.sqlite`` beside ``library.sqlite``: one FTS5 row per page,
plus a row 0 per book holding its title and author.  Text is folded first (case,
vowel marks, Arabic/Urdu letter variants), so ``کِتاب`` and ``كتاب`` match.

``index_book`` brings one book up to date and is safe to repeat; ``backfill``
does so for every book whose stored text changed since it was indexed.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from maktaba.documents import fold, folded_words, snippet

DEFAULT_LIBRARY_DB = "/data/maktaba/library.sqlite"
MAX_TERMS = 12
QUERY_SECONDS = 15
# Ranking reads every matching page, so a word found on most pages is ranked over a sample of them.
MAX_RANKED = 60_000
# rowid = book number * ROWS_PER_BOOK + page number
ROWS_PER_BOOK = 1_000_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY, lang TEXT NOT NULL, book_id TEXT NOT NULL,
    stamp TEXT NOT NULL, page_aligned INTEGER NOT NULL,
    UNIQUE (lang, book_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5(
    lang, body, tokenize="unicode61 remove_diacritics 0 categories 'L* N* Co Mn Mc'"
);
"""
# Changes whenever a book's stored text is rewritten.
_STAMP = "ingested_at || '|' || page_count || '|' || text_chars || '|' || page_aligned"


def index_path(library_db: str) -> Path:
    return Path(library_db).with_name("search.sqlite")


# ---- searching -------------------------------------------------------------
def query_terms(query: str) -> List[str]:
    return list(dict.fromkeys(folded_words(query)))[:MAX_TERMS]


class LibrarySearch:
    def __init__(self, library_db: Optional[str] = None, *, index_db: Optional[str] = None, library: Any = None):
        # SQLite deployments pass library_db (search.sqlite sits beside it).
        # The MySQL/WordPress deployment passes index_db and a MySQLLibrary.
        if index_db is not None:
            self.index_db = Path(index_db)
            self.library_db = str(library_db) if library_db else None
        else:
            self.library_db = str(library_db or DEFAULT_LIBRARY_DB)
            self.index_db = index_path(self.library_db)
        self.library = library

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(f"{self.index_db.resolve().as_uri()}?mode=ro", uri=True, timeout=15)
        con.row_factory = sqlite3.Row
        if self.library_db:
            con.execute("ATTACH DATABASE ? AS lib", (f"{Path(self.library_db).resolve().as_uri()}?mode=ro",))
        deadline = time.monotonic() + QUERY_SECONDS
        con.set_progress_handler(lambda: time.monotonic() > deadline, 100_000)
        return con

    def search_books(self, q: str, lang: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
        """Best matching books, each with its best matching page.

        ``page`` is None when the book's text is not stored by PDF page.
        """
        terms = query_terms(q)
        if not terms:
            return []
        limit = max(1, min(int(limit), 100))
        with closing(self._connect()) as con:
            # Every word, else drop trailing words but keep at least half of them.
            for count in range(len(terms), len(terms) // 2, -1):
                hits = self._best_pages(con, terms[:count], lang, limit)
                if hits:
                    return [r for r in (self._result(con, book, page, terms[:count]) for book, page in hits) if r]
        return []

    @staticmethod
    def _best_pages(con: sqlite3.Connection, terms: List[str], lang: Optional[str], limit: int) -> List[Tuple[int, int]]:
        match = "body : (" + " AND ".join(f'"{t}"' for t in terms) + ")"
        if lang:
            match = f'lang : "{re.sub(r"[^a-z]", "", lang)}" AND {match}'
        rows = con.execute(
            "SELECT id FROM (SELECT rowid AS id, bm25(pages, 0.0, 1.0) AS score FROM pages WHERE pages MATCH ? LIMIT ?) "
            "ORDER BY score LIMIT ?",
            (match, MAX_RANKED, max(200, limit * 20)),
        )
        best: Dict[int, int] = {}
        for (rowid,) in rows:
            book, page = divmod(rowid, ROWS_PER_BOOK)
            # A page says more than a title match, but keeps the title's rank.
            if not best.get(book):
                best[book] = page
        return list(best.items())[:limit]

    def _result(self, con: sqlite3.Connection, book: int, page: int, terms: List[str]) -> Optional[Dict[str, Any]]:
        if self.library is not None:
            return self._mysql_result(con, book, page, terms)
        row = con.execute(
            "SELECT l.lang, l.book_id, l.title, l.author, l.fann, l.maslak, l.century, l.source, b.page_aligned "
            "FROM books b JOIN lib.library l ON l.lang=b.lang AND l.book_id=b.book_id WHERE b.id=?", (book,)).fetchone()
        if row is None:  # Removed from the library since it was indexed.
            return None
        result = dict(row)
        aligned = result.pop("page_aligned")
        result["page"] = page if page and aligned else None
        if page:
            stored = con.execute("SELECT text FROM lib.library_pages WHERE lang=? AND book_id=? AND page_no=?",
                                 (row["lang"], row["book_id"], page)).fetchone()
            text = stored["text"] if stored else ""
            if terms[0] not in fold(text):  # The book was rewritten and is waiting to be indexed again.
                text = con.execute("SELECT body FROM pages WHERE rowid=?", (book * ROWS_PER_BOOK + page,)).fetchone()[0]
        else:
            text = f"{row['title']} {row['author']}"
        result["snippet"] = snippet(text, terms, whole_words=True)
        return result

    def _mysql_result(self, con: sqlite3.Connection, book: int, page: int, terms: List[str]) -> Optional[Dict[str, Any]]:
        b = con.execute("SELECT lang, book_id, page_aligned FROM books WHERE id=?", (book,)).fetchone()
        if b is None:
            return None
        data = self.library.get_book(b["lang"], b["book_id"])
        if data is None:  # Removed from MySQL since it was indexed.
            return None
        page_aligned = bool(b["page_aligned"])
        result: Dict[str, Any] = {
            "lang": data["lang"], "book_id": data["book_id"], "title": data["title"],
            "author": data.get("author") or "", "fann": data.get("fann") or "",
            "maslak": data.get("maslak") or "", "century": data.get("century"),
            "source": data.get("source") or "",
            "page": page if page and page_aligned else None,
        }
        if page:
            stored = self.library.get_page(b["lang"], b["book_id"], page)
            text = (stored or {}).get("text") or ""
            if terms[0] not in fold(text):
                row = con.execute("SELECT body FROM pages WHERE rowid=?", (book * ROWS_PER_BOOK + page,)).fetchone()
                text = row["body"] if row else ""
        else:
            text = f"{data['title']} {data.get('author') or ''}"
        result["snippet"] = snippet(text, terms, whole_words=True)
        return result


# ---- indexing --------------------------------------------------------------
def open_index(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(str(path), timeout=120, isolation_level=None)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA cache_size=-65536")
    con.executescript(SCHEMA)
    return con


def index_book(library: sqlite3.Connection, lang: str, book_id: str, index: Optional[sqlite3.Connection] = None) -> int:
    """Make the index match the library for one book; returns the number of rows changed."""
    if index is None:
        library_db = next(row[2] for row in library.execute("PRAGMA database_list") if row[1] == "main")
        with closing(open_index(index_path(library_db))) as own:
            return index_book(library, lang, book_id, own)
    key = (lang, book_id)
    book = library.execute(
        f"SELECT title, author, page_aligned, {_STAMP} FROM library WHERE lang=? AND book_id=?", key).fetchone()
    wanted: Dict[int, str] = {}
    if book is not None:
        wanted[0] = fold(f"{book[0]} {book[1]}")
        for page, text in library.execute("SELECT page_no, text FROM library_pages WHERE lang=? AND book_id=?", key):
            if text and text.strip():
                wanted[page] = fold(text)
    index.execute("BEGIN IMMEDIATE")
    try:
        if book is not None:
            index.execute(
                "INSERT INTO books (lang, book_id, stamp, page_aligned) VALUES (?,?,?,?) "
                "ON CONFLICT (lang, book_id) DO UPDATE SET stamp=excluded.stamp, page_aligned=excluded.page_aligned",
                (*key, book[3], book[2]))
        found = index.execute("SELECT id FROM books WHERE lang=? AND book_id=?", key).fetchone()
        changed = 0
        if found is not None:
            base = found[0] * ROWS_PER_BOOK
            stale = []
            for rowid, body in index.execute(
                    "SELECT rowid, body FROM pages WHERE rowid BETWEEN ? AND ?", (base, base + ROWS_PER_BOOK - 1)):
                if wanted.get(rowid - base) == body:
                    del wanted[rowid - base]
                else:
                    stale.append((rowid,))
            index.executemany("DELETE FROM pages WHERE rowid=?", stale)
            index.executemany("INSERT INTO pages (rowid, lang, body) VALUES (?,?,?)",
                              [(base + page, lang, body) for page, body in wanted.items()])
            changed = len(stale) + len(wanted)
            if book is None:
                index.execute("DELETE FROM books WHERE id=?", found)
        index.execute("COMMIT")
        return changed
    except BaseException:
        index.execute("ROLLBACK")
        raise


def backfill(library_db: str, progress: bool = True) -> int:
    """Index every book that is new, changed or gone since it was last indexed."""
    with closing(sqlite3.connect(library_db, timeout=60)) as library, closing(open_index(index_path(library_db))) as index:
        current = {(r[0], r[1]): r[2] for r in library.execute(f"SELECT lang, book_id, {_STAMP} FROM library")}
        indexed = {(r[0], r[1]): r[2] for r in index.execute("SELECT lang, book_id, stamp FROM books")}
        todo = [key for key in current.keys() | indexed.keys() if current.get(key) != indexed.get(key)]
        rows, started = 0, time.time()
        for done, (lang, book_id) in enumerate(todo, 1):
            rows += index_book(library, lang, book_id, index)
            if progress and (done % 100 == 0 or done == len(todo)):
                print(f"{done}/{len(todo)} books, {rows} pages, {time.time() - started:.0f}s", file=sys.stderr, flush=True)
    return len(todo)


def build_from_library(library: Any, index_db: str, progress: bool = True, rebuild: bool = True) -> Dict[str, int]:
    """Build ``search.sqlite`` from any object implementing iter_books/iter_pages.

    Used by the MySQL deployment on DreamHost.  Rows use the same layout as
    ``index_book`` so :class:`LibrarySearch` works unchanged.
    """
    index = open_index(Path(index_db))
    try:
        if rebuild:
            index.execute("DELETE FROM pages")
            index.execute("DELETE FROM books")
        books = library.iter_books()
        pages_written = 0
        started = time.time()
        for done, book in enumerate(books, 1):
            lang, book_id = book["lang"], book["book_id"]
            stamp = f"{book.get('ingested_at') or ''}|{int(book.get('page_count') or 0)}|{int(book.get('text_chars') or 0)}|{int(book.get('page_aligned') or 0)}"
            index.execute("BEGIN IMMEDIATE")
            try:
                cur = index.execute(
                    "INSERT INTO books (lang, book_id, stamp, page_aligned) VALUES (?,?,?,?) "
                    "ON CONFLICT (lang, book_id) DO UPDATE SET stamp=excluded.stamp, page_aligned=excluded.page_aligned",
                    (lang, book_id, stamp, int(book.get("page_aligned") or 0)))
                found = index.execute("SELECT id FROM books WHERE lang=? AND book_id=?", (lang, book_id)).fetchone()
                book_no = found[0]
                base = book_no * ROWS_PER_BOOK
                rows = [(base, lang, fold(f"{book.get('title') or ''} {book.get('author') or ''}"))]
                for page_no, text in library.iter_pages(lang, book_id):
                    if text and text.strip():
                        rows.append((base + int(page_no), lang, fold(text)))
                index.executemany("INSERT INTO pages (rowid, lang, body) VALUES (?,?,?)", rows)
                pages_written += len(rows)
                index.execute("COMMIT")
            except BaseException:
                index.execute("ROLLBACK")
                raise
            if progress and (done % 25 == 0 or done == len(books)):
                print(f"[search] {done}/{len(books)} books, {pages_written} rows, {time.time() - started:.0f}s",
                      file=sys.stderr, flush=True)
        return {"books": len(books), "rows": pages_written}
    finally:
        index.close()


def status(library_db: str) -> Dict[str, int]:
    with closing(sqlite3.connect(f"{Path(library_db).resolve().as_uri()}?mode=ro", uri=True, timeout=15)) as con:
        con.execute("ATTACH DATABASE ? AS idx", (f"{index_path(library_db).resolve().as_uri()}?mode=ro",))
        total, current = con.execute(
            f"SELECT COUNT(*), SUM(b.stamp IS {_STAMP.replace('page_aligned', 'l.page_aligned')}) FROM library l "
            "LEFT JOIN idx.books b ON b.lang=l.lang AND b.book_id=l.book_id").fetchone()
    return {"library_books": total, "indexed_books": current or 0}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Library-wide full-text search")
    parser.add_argument("--library-db", default=DEFAULT_LIBRARY_DB)
    parser.add_argument("--index-db", help="explicit search.sqlite (used instead of the file beside --library-db)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="how many books are indexed and current")
    sub.add_parser("backfill", help="index every new or changed book")
    one = sub.add_parser("index", help="index one book")
    one.add_argument("lang")
    one.add_argument("book_id")
    query = sub.add_parser("query")
    query.add_argument("q")
    query.add_argument("--lang")
    query.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)
    if args.cmd == "status":
        out: Any = status(args.library_db)
    elif args.cmd == "backfill":
        out = {"books": backfill(args.library_db)}
    elif args.cmd == "index":
        with closing(sqlite3.connect(args.library_db, timeout=60)) as library:
            out = {"rows_changed": index_book(library, args.lang, args.book_id)}
    else:
        if args.index_db:
            out = LibrarySearch(index_db=args.index_db).search_books(args.q, lang=args.lang, limit=args.limit)
        else:
            out = LibrarySearch(args.library_db).search_books(args.q, lang=args.lang, limit=args.limit)
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
