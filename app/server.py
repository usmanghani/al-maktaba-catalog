#!/usr/bin/env python3
"""HTTP API + web UI for the Al-Maktaba catalog.

Standard library only (no dependencies). Run:
  python3 app/server.py --db catalog.sqlite --host 127.0.0.1 --port 8080
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from maktaba.catalog import Catalog  # noqa: E402
from maktaba.library import Library  # noqa: E402
from maktaba.search import get_search_client  # noqa: E402

STATIC_DIR = Path(__file__).resolve().parent / "static"

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}


class CatalogHandler(BaseHTTPRequestHandler):
    server_version = "MaktabaCatalog/0.1"
    protocol_version = "HTTP/1.1"

    # -- plumbing ----------------------------------------------------------
    @property
    def catalog(self) -> Catalog:
        return self.server.catalog  # type: ignore[attr-defined]

    @property
    def library(self) -> Library:
        return self.server.library  # type: ignore[attr-defined]

    @property
    def search(self):
        return self.server.search  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self.server, "quiet", False):  # type: ignore[attr-defined]
            return
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status: int, body: bytes, content_type: str, extra: Optional[Dict[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        # Full-text reader/search payloads are for interactive reading, not bulk indexing.
        # Public catalog metadata/SSR pages remain indexable; see /robots.txt and /llms.txt.
        if (self.path.startswith("/api/reader") or self.path.startswith("/api/library/search")
                or self.path.startswith("/api/page-image")):
            self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        if extra:
            for key, value in extra.items():
                self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status=status)

    @staticmethod
    def _param(query: Dict[str, list], name: str, default: Optional[str] = None) -> Optional[str]:
        values = query.get(name)
        if not values:
            return default
        return values[0]

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        path = parts.path
        query = parse_qs(parts.query, keep_blank_values=True)
        try:
            if path.startswith("/api/"):
                self._handle_api(path, query)
            else:
                self._serve_static(path)
        except ValueError as exc:
            self._error(400, str(exc))
        except BrokenPipeError:
            pass
        except Exception:  # pragma: no cover - defensive
            traceback.print_exc()
            self._error(500, "internal server error")

    # -- API ---------------------------------------------------------------
    def _handle_api(self, path: str, query: Dict[str, list]) -> None:
        if path == "/api/health":
            stats = self.catalog.stats()
            self._json(
                {
                    "status": "ok",
                    "books": stats["total_books"],
                    "updated": stats["updated"],
                    "built_at": stats["built_at"],
                }
            )
            return
        if path == "/api/stats":
            stats = self.catalog.stats()
            stats["library_books"] = self.library.count()
            self._json(stats)
            return
        if path == "/api/languages":
            self._json({"languages": self.catalog.languages()})
            return
        if path == "/api/filters":
            lang = self._param(query, "lang", "ur") or "ur"
            self._json(self.catalog.filters(lang))
            return
        if path == "/api/books":
            lang = self._param(query, "lang", "ur") or "ur"
            q = self._param(query, "q") or None
            default_sort = "relevance" if q else "downloads"
            try:
                limit = int(self._param(query, "limit", "30") or "30")
                offset = int(self._param(query, "offset", "0") or "0")
            except ValueError:
                raise ValueError("limit and offset must be integers")
            result = self.catalog.search(
                lang=lang,
                q=q,
                fann=self._param(query, "fann") or None,
                maslak=self._param(query, "maslak") or None,
                century=self._param(query, "century") or None,
                source=self._param(query, "source") or None,
                section=self._param(query, "section") or None,
                author=self._param(query, "author") or None,
                sort=self._param(query, "sort", default_sort) or default_sort,
                limit=limit,
                offset=offset,
            )
            readable_keys = self.library.keys(lang)
            for book in result["books"]:
                book["readable"] = book["book_id"] in readable_keys
            self._json(result)
            return
        if path == "/api/book":
            lang = self._param(query, "lang", "ur") or "ur"
            book_id = self._param(query, "id")
            if not book_id:
                raise ValueError("missing required parameter: id")
            book = self.catalog.get_book(lang, book_id)
            if book is None:
                self._error(404, "book not found")
                return
            book["readable"] = self.library.get_book(lang, book_id) is not None
            self._json(book)
            return
        if path == "/api/authors":
            lang = self._param(query, "lang", "ur") or "ur"
            q = self._param(query, "q") or None
            try:
                limit = int(self._param(query, "limit", "50") or "50")
            except ValueError:
                raise ValueError("limit must be an integer")
            self._json({"lang": lang, "authors": self.catalog.authors(lang, q, limit)})
            return
        if path == "/api/library":
            lang = self._param(query, "lang") or None
            try:
                limit = int(self._param(query, "limit", "100") or "100")
            except ValueError:
                raise ValueError("limit must be an integer")
            self._json({"total": self.library.count(), "books": self.library.list_books(lang, limit)})
            return
        if path == "/api/library/search":
            q = self._param(query, "q")
            if not q:
                raise ValueError("missing required parameter: q")
            lang = self._param(query, "lang") or None
            try:
                limit = int(self._param(query, "limit", "20") or "20")
            except ValueError:
                raise ValueError("limit must be an integer")
            results = self.search.search_books(q, lang=lang, limit=limit)
            self._json({"query": q, "total": len(results), "results": results})
            return
        if path == "/api/reader":
            lang = self._param(query, "lang", "ur") or "ur"
            book_id = self._param(query, "id")
            if not book_id:
                raise ValueError("missing required parameter: id")
            try:
                page = int(self._param(query, "page", "1") or "1")
            except ValueError:
                raise ValueError("page must be an integer")
            data = self.library.get_page(lang, book_id, page)
            if data is None:
                self._error(404, "book is not available for online reading")
                return
            self._json(data)
            return
        if path == "/api/page-image":
            lang = self._param(query, "lang", "ur") or "ur"
            book_id = self._param(query, "id")
            if not book_id:
                raise ValueError("missing required parameter: id")
            try:
                page = int(self._param(query, "page", "1") or "1")
            except ValueError:
                raise ValueError("page must be an integer")
            data = self.library.get_page(lang, book_id, page)
            if data is None:
                self._error(404, "book is not available for online reading")
                return
            image_key = data.get("image_key")
            if not image_key:
                self._error(404, "page image not available for this book")
                return
            agentfs_root = Path(os.environ.get("MAKTABA_AGENTFS_ROOT", "/data/agentfs")).resolve()
            image_path = (agentfs_root / image_key).resolve()
            if agentfs_root not in image_path.parents or not image_path.is_file():
                self._error(404, "page image not found")
                return
            body = image_path.read_bytes()
            self._send(200, body, "image/jpeg", extra={"X-Robots-Tag": "noindex, nofollow, noarchive"})
            return
        if path == "/api/reader/search":
            lang = self._param(query, "lang", "ur") or "ur"
            book_id = self._param(query, "id")
            if not book_id:
                raise ValueError("missing required parameter: id")
            q = self._param(query, "q") or ""
            try:
                limit = int(self._param(query, "limit", "50") or "50")
            except ValueError:
                raise ValueError("limit must be an integer")
            if not q.strip():
                raise ValueError("missing required parameter: q")
            data = self.search.search_book(lang, book_id, q, limit=limit)
            if data.get("total") == 0 and self.library.get_book(lang, book_id) is None:
                self._error(404, "book is not available for online reading")
                return
            self._json(data)
            return
        if path == "/api/author":
            lang = self._param(query, "lang", "ur") or "ur"
            name = self._param(query, "name")
            if not name:
                raise ValueError("missing required parameter: name")
            try:
                limit = int(self._param(query, "limit", "100") or "100")
                offset = int(self._param(query, "offset", "0") or "0")
            except ValueError:
                raise ValueError("limit and offset must be integers")
            author = self.catalog.get_author(name, lang=lang, limit=limit, offset=offset)
            if author is None:
                self._error(404, "author not found")
                return
            self._json(author)
            return
        self._error(404, "unknown API endpoint")

    # -- static files ------------------------------------------------------
    def _serve_static(self, path: str) -> None:
        if path == "/robots.txt":
            body = (
                "User-agent: *\n"
                "Allow: /$\n"
                "Allow: /static/\n"
                "Allow: /api/books\n"
                "Allow: /api/book\n"
                "Allow: /api/languages\n"
                "Allow: /api/filters\n"
                "Allow: /api/stats\n"
                "Disallow: /api/reader\n"
                "Disallow: /api/reader/search\n"
                "Disallow: /api/library/search\n"
                "Disallow: /api/library\n"
                "# Full book text is served page-by-page only through the interactive reader;\n"
                "# bulk export endpoints are intentionally absent.\n"
            )
            self._send(200, body.encode("utf-8"), "text/plain; charset=utf-8")
            return
        if path == "/llms.txt":
            body = (
                "# Al-Maktaba Catalog\n"
                "> Searchable catalog of Islamic books with an interactive reader; backing originals live in private S3.\n\n"
                "Allowed for search/AI discovery: catalog metadata pages/endpoints (/api/books, /api/book, "
                "/api/author, /api/stats) and short search snippets.\n"
                "Not allowed for automated bulk indexing: /api/reader, /api/reader/search, /api/library/search; "
                "page-by-page reader responses require an interactive session and are rate-limited.\n"
                "License/provenance: metadata is from Al-Maktaba al-Basiqa; linked/downloaded books retain their "
                "authors'/publishers' rights. Please attribute and respect source terms.\n"
            )
            self._send(200, body.encode("utf-8"), "text/plain; charset=utf-8")
            return
        if path in ("/", "/index.html"):
            file_path = STATIC_DIR / "index.html"
        elif path.startswith("/static/"):
            name = path[len("/static/"):]
            if "/" in name or "\\" in name or name.startswith("."):
                self._error(404, "not found")
                return
            file_path = STATIC_DIR / name
        else:
            self._error(404, "not found")
            return
        if not file_path.is_file():
            self._error(404, "not found")
            return
        body = file_path.read_bytes()
        ctype = CONTENT_TYPES.get(file_path.suffix.lower()) or mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        self._send(200, body, ctype)


def create_server(
    db_path: str,
    host: str = "127.0.0.1",
    port: int = 8080,
    quiet: bool = False,
    library_db: Optional[str] = None,
    search_client: Optional[Any] = None,
) -> ThreadingHTTPServer:
    catalog = Catalog(db_path)
    lib_path = library_db if library_db is not None else os.environ.get("MAKTABA_LIBRARY_DB", "/data/maktaba/library.sqlite")
    search = search_client if search_client is not None else get_search_client()
    server = ThreadingHTTPServer((host, port), CatalogHandler)
    server.catalog = catalog  # type: ignore[attr-defined]
    server.library = Library(lib_path)  # type: ignore[attr-defined]
    server.search = search  # type: ignore[attr-defined]
    server.quiet = quiet  # type: ignore[attr-defined]
    return server


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=os.environ.get("MAKTABA_DB", "catalog.sqlite"), help="path to catalog.sqlite")
    parser.add_argument("--library-db", default=os.environ.get("MAKTABA_LIBRARY_DB", "/data/maktaba/library.sqlite"), help="path to library.sqlite")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("MAKTABA_PORT", "8080")), help="port (default 8080)")
    parser.add_argument("--quiet", action="store_true", help="disable request logging")
    args = parser.parse_args(argv)
    try:
        server = create_server(args.db, args.host, args.port, quiet=args.quiet, library_db=args.library_db)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"Al-Maktaba catalog UI/API on http://{args.host}:{args.port} (db: {args.db})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
