"""External full-text search for the Al-Maktaba library.

SQLite stays the reader/content store (library.sqlite) but full-text search is offloaded
to an external engine. The active self-hosted backend is Meilisearch (HTTP API); the
same interface maps to Turbopuffer / OpenSearch / Quickwit in production.

Index: one document per page, id = "<lang>:<book_id>:<page>".
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

DEFAULT_MEILI_URL = "http://127.0.0.1:7700"
DEFAULT_INDEX = "maktaba_pages"
DEFAULT_KEY_FILE = "/data/maktaba/secrets/meili.key"
DEFAULT_LIBRARY_DB = "/data/maktaba/library.sqlite"


def read_secret(env_name: str, file_path: str) -> str:
    val = os.environ.get(env_name, "").strip()
    if val:
        return val
    try:
        return Path(file_path).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


class SearchError(RuntimeError):
    pass


_INDEX_READY: set = set()


class MeilisearchClient:
    """Minimal stdlib HTTP client for Meilisearch."""

    def __init__(self, url: Optional[str] = None, api_key: Optional[str] = None, index: Optional[str] = None):
        self.url = (url or os.environ.get("MAKTABA_MEILI_URL") or DEFAULT_MEILI_URL).rstrip("/")
        self.api_key = api_key if api_key is not None else read_secret("MEILI_MASTER_KEY", DEFAULT_KEY_FILE)
        self.index = index or os.environ.get("MAKTABA_MEILI_INDEX") or DEFAULT_INDEX
        self.backend = "meilisearch"
        self._index_ready = False

    def _request(
        self, method: str, path: str, body: Any = None, params: Optional[Dict[str, Any]] = None, timeout: float = 30.0
    ) -> Any:
        url = self.url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else None
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:500]
            except Exception:
                pass
            raise SearchError(f"meilisearch {method} {path} -> HTTP {exc.code}: {detail}") from exc
        except Exception as exc:
            raise SearchError(f"meilisearch {method} {path} failed: {type(exc).__name__}: {exc}") from exc

    def health(self) -> bool:
        data = self._request("GET", "/health", timeout=5)
        return bool(data and data.get("status") == "available")

    def wait_task(self, task_uid: Any, timeout: float = 120.0) -> Dict[str, Any]:
        if task_uid is None:
            return {"status": "succeeded"}
        deadline = time.time() + timeout
        while time.time() < deadline:
            task = self._request("GET", f"/tasks/{task_uid}", timeout=10)
            status = (task or {}).get("status")
            if status == "succeeded":
                return task
            if status in ("failed", "canceled"):
                raise SearchError(f"meilisearch task {task_uid} {status}: {task.get('error')}")
            time.sleep(0.15)
        raise SearchError(f"meilisearch task {task_uid} timed out after {timeout}s")

    def ensure_index(self) -> None:
        # Check/setup the index once per process; never block ingestion or every
        # worker startup on a settings task queued behind heavy page indexing.
        key = (self.url, self.index)
        if self._index_ready or key in _INDEX_READY:
            self._index_ready = True
            return
        marker = Path(os.environ.get("MAKTABA_MEILI_READY_FILE", "/data/maktaba/.meili-index-ready"))
        marker_value = f"{self.url}|{self.index}"
        try:
            if marker.is_file() and marker.read_text(encoding="utf-8").strip() == marker_value:
                _INDEX_READY.add(key)
                self._index_ready = True
                return
        except OSError:
            pass
        created = False
        try:
            self._request("GET", f"/indexes/{self.index}", timeout=60)
        except SearchError as exc:
            if "HTTP 404" not in str(exc):
                raise
            task = self._request("POST", "/indexes", {"uid": self.index, "primaryKey": "id"}, timeout=60)
            self.wait_task((task or {}).get("taskUid"), timeout=60)
            created = True
        if created:
            settings = {
                "searchableAttributes": ["title", "author", "text"],
                "filterableAttributes": ["lang", "book_id", "source", "fann", "maslak", "content_source"],
                "sortableAttributes": ["page"],
                "rankingRules": ["words", "typo", "proximity", "attribute", "sort", "exactness"],
                "pagination": {"maxTotalHits": 10000},
                "typoTolerance": {"enabled": True},
            }
            # 202 Accepted is enough; do not wait for the settings task to run.
            self._request("PATCH", f"/indexes/{self.index}/settings", settings, timeout=60)
        _INDEX_READY.add(key)
        self._index_ready = True
        try:
            marker.write_text(marker_value + "\n", encoding="utf-8")
        except OSError:
            pass

    def upsert_pages(self, docs: List[Dict[str, Any]], wait: bool = True) -> int:
        if not docs:
            return 0
        # Keep payloads modest so Meilisearch's indexer can flush between batches.
        chunk_size = 400
        for start in range(0, len(docs), chunk_size):
            chunk = docs[start : start + chunk_size]
            task = self._request(
                "POST", f"/indexes/{self.index}/documents", chunk, params={"primaryKey": "id"}, timeout=120
            )
            if wait:
                self.wait_task((task or {}).get("taskUid"), timeout=600)
        return len(docs)

    def delete_pages_after(self, lang: str, book_id: str, last: int) -> None:
        """Drop indexed pages beyond the end of a book whose text was replaced."""
        body = {
            "q": "", "limit": 1, "sort": ["page:desc"], "attributesToRetrieve": ["page"],
            "filter": f'lang = "{_escape_filter(lang)}" AND book_id = "{_escape_filter(book_id)}"',
        }
        hits = (self._request("POST", f"/indexes/{self.index}/search", body) or {}).get("hits") or []
        indexed = int(hits[0].get("page") or 0) if hits else 0
        if indexed > last:
            self._request("POST", f"/indexes/{self.index}/documents/delete-batch",
                          [_page_id(lang, book_id, page) for page in range(last + 1, indexed + 1)])

    def search_books(self, q: str, lang: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
        query = (q or "").strip()
        if not query:
            return []
        limit = max(1, min(int(limit), 100))
        body: Dict[str, Any] = {
            "q": query,
            "limit": min(200, max(limit * 8, 40)),
            "attributesToRetrieve": ["lang", "book_id", "title", "author", "fann", "maslak", "century", "source",
                                     "page", "content_source", "page_aligned"],
            "attributesToCrop": ["text"],
            "cropLength": 24,
            "highlightPreTag": "⟦",
            "highlightPostTag": "⟧",
        }
        if lang:
            body["filter"] = f'lang = "{_escape_filter(lang)}"'
        data = self._request("POST", f"/indexes/{self.index}/search", body)
        hits = (data or {}).get("hits") or []
        grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
        order: List[Tuple[str, str]] = []
        for hit in hits:
            key = (hit.get("lang") or "", hit.get("book_id") or "")
            if not key[1]:
                continue
            if key in grouped:
                continue
            order.append(key)
            formatted = hit.get("_formatted") or {}
            snippet = formatted.get("text") or (hit.get("text") or "")[:300]
            grouped[key] = {
                "lang": hit.get("lang"),
                "book_id": hit.get("book_id"),
                "title": hit.get("title"),
                "author": hit.get("author"),
                "fann": hit.get("fann"),
                "maslak": hit.get("maslak"),
                "century": hit.get("century"),
                "source": hit.get("source"),
                # Entries indexed before pages were aligned count text chunks, not pages.
                "page": hit.get("page") if hit.get("page_aligned") or hit.get("content_source") == "vlm_ocr" else None,
                "snippet": snippet,
            }
            if len(order) >= limit:
                break
        return [grouped[k] for k in order[:limit]]

    def search_book(self, lang: str, book_id: str, q: str, limit: int = 50) -> Dict[str, Any]:
        query = (q or "").strip()
        if not query:
            raise ValueError("missing search query q")
        limit = max(1, min(int(limit), 200))
        body: Dict[str, Any] = {
            "q": query,
            "limit": min(500, max(limit * 2, 100)),
            "filter": f'lang = "{_escape_filter(lang)}" AND book_id = "{_escape_filter(book_id)}"',
            "attributesToRetrieve": ["page"],
            "attributesToCrop": ["text"],
            "cropLength": 24,
            "highlightPreTag": "⟦",
            "highlightPostTag": "⟧",
            "sort": ["page:asc"],
        }
        data = self._request("POST", f"/indexes/{self.index}/search", body)
        hits = (data or {}).get("hits") or []
        matches = []
        seen = set()
        for hit in hits:
            page = hit.get("page")
            if page in seen:
                continue
            seen.add(page)
            formatted = hit.get("_formatted") or {}
            matches.append({"page": page, "snippet": formatted.get("text") or ""})
            if len(matches) >= limit:
                break
        return {"total": len(matches), "matches": matches, "estimated_total": (data or {}).get("estimatedTotalHits")}


def _escape_filter(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"')


def _page_id(lang: str, book_id: str, page: int) -> str:
    return hashlib.sha1(f"{lang}\0{book_id}\0{page}".encode("utf-8")).hexdigest()


def get_search_client() -> MeilisearchClient:
    backend = os.environ.get("MAKTABA_SEARCH_BACKEND", "meilisearch").lower()
    if backend in ("meili", "meilisearch", ""):
        return MeilisearchClient()
    raise SearchError(f"unsupported MAKTABA_SEARCH_BACKEND={backend!r} (active backend: meilisearch)")


def _book_docs(con: sqlite3.Connection, lang: str, book_id: str) -> Tuple[int, List[Dict[str, Any]]]:
    row = con.execute(
        "SELECT lang, book_id, title, author, fann, maslak, century, source, content_source, page_aligned "
        "FROM library WHERE lang = ? AND book_id = ?",
        (lang, book_id),
    ).fetchone()
    if row is None:
        return 0, []
    pages = con.execute(
        "SELECT page_no, text FROM library_pages WHERE lang = ? AND book_id = ? ORDER BY page_no",
        (lang, book_id),
    ).fetchall()
    # Callers may pass a connection with either sqlite3.Row or tuple rows.
    # The SELECT order is fixed: lang, book_id, title, author, fann, maslak, century, source, content_source, page_aligned.
    title = row[2] or ""
    author = row[3] or ""
    fann = row[4] or ""
    maslak = row[5] or ""
    century = row[6]
    source = row[7] or ""
    content_source = row[8] or ""
    page_aligned = bool(row[9])
    docs: List[Dict[str, Any]] = []
    for page_row in pages:
        page_no, text = page_row[0], page_row[1]
        docs.append({
            "id": _page_id(lang, book_id, page_no),
            "lang": lang,
            "book_id": book_id,
            "title": title,
            "author": author,
            "fann": fann,
            "maslak": maslak,
            "century": century,
            "source": source,
            "content_source": content_source,
            "page_aligned": page_aligned,
            "page": page_no,
            "text": text or "",
        })
    return len(docs), docs


def reindex_book_from_con(
    con: sqlite3.Connection, lang: str, book_id: str, client: Optional[MeilisearchClient] = None, wait: bool = True
) -> int:
    client = client or get_search_client()
    client.ensure_index()
    _, docs = _book_docs(con, lang, book_id)
    if not docs:
        return 0
    client.delete_pages_after(lang, book_id, docs[-1]["page"])
    return client.upsert_pages(docs, wait=wait)


def reindex_book(lang: str, book_id: str, library_db: str = DEFAULT_LIBRARY_DB, client: Optional[MeilisearchClient] = None) -> int:
    con = sqlite3.connect(str(library_db), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    try:
        return reindex_book_from_con(con, lang, book_id, client)
    finally:
        con.close()


def reindex_all(
    library_db: str = DEFAULT_LIBRARY_DB,
    client: Optional[MeilisearchClient] = None,
    batch_size: int = 400,
    progress: bool = True,
) -> int:
    client = client or get_search_client()
    client.ensure_index()
    con = sqlite3.connect(str(library_db), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    total_docs = 0
    total_books = 0
    batch: List[Dict[str, Any]] = []
    try:
        books = con.execute("SELECT lang, book_id FROM library ORDER BY lang, book_id").fetchall()
        for i, row in enumerate(books, 1):
            _, docs = _book_docs(con, row["lang"], row["book_id"])
            total_books += 1
            batch.extend(docs)
            if len(batch) >= batch_size:
                client.upsert_pages(batch, wait=True)
                total_docs += len(batch)
                batch = []
                if progress:
                    print(f"reindexed {total_books}/{len(books)} books, {total_docs} pages", file=sys.stderr, flush=True)
        if batch:
            client.upsert_pages(batch, wait=True)
            total_docs += len(batch)
    finally:
        con.close()
    if progress:
        print(f"done: {total_books} books, {total_docs} pages", file=sys.stderr, flush=True)
    return total_docs


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library-db", default=DEFAULT_LIBRARY_DB)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("health")
    q = sub.add_parser("query")
    q.add_argument("q")
    q.add_argument("--lang")
    q.add_argument("--limit", type=int, default=10)
    r = sub.add_parser("reindex")
    r.add_argument("--book-lang")
    r.add_argument("--book-id")
    r.add_argument("--batch-size", type=int, default=400)
    sub.add_parser("setup")
    args = parser.parse_args(argv)
    client = get_search_client()
    if args.cmd == "health":
        print(json.dumps({"backend": client.backend, "url": client.url, "index": client.index, "healthy": client.health()}))
        return 0
    if args.cmd == "setup":
        client.ensure_index()
        print(json.dumps({"index": client.index, "settings": "ok"}))
        return 0
    if args.cmd == "query":
        print(json.dumps(client.search_books(args.q, lang=args.lang, limit=args.limit), ensure_ascii=False, indent=1))
        return 0
    if args.cmd == "reindex":
        if args.book_lang and args.book_id:
            n = reindex_book(args.book_lang, args.book_id, args.library_db, client)
            print(json.dumps({"books": 1, "pages": n}))
        else:
            n = reindex_all(args.library_db, client, args.batch_size)
            print(json.dumps({"pages": n}))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
