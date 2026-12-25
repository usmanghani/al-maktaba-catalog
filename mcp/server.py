#!/usr/bin/env python3
"""MCP connector for the Al-Maktaba catalog.

Speaks newline-delimited JSON-RPC 2.0 on stdin/stdout (stdio transport) and also
exposes :func:`handle_rpc` for the HTTP streamable endpoint (`POST /mcp`).

Tools:
  - search_books
  - get_book
  - get_stats
  - list_filters
  - list_authors
  - get_author
  - search_library
  - get_library_book
  - get_library_page
  - get_daily_reading
  - list_podcast_episodes
  - export_notebook

Run:
  python3 mcp/server.py --db catalog.sqlite
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from maktaba.catalog import Catalog  # noqa: E402
from maktaba import __version__  # noqa: E402

DEFAULT_PROTOCOL = "2024-11-05"
LANGUAGES = ("ur", "ar", "en", "hi")
GENDERS = ("male", "female")
DEFAULT_LIBRARY_DB = "/data/maktaba/library.sqlite"

TOOLS = [
    {
        "name": "search_books",
        "description": (
            "Search the Al-Maktaba al-Basiqa catalog by title/author/keywords and filter by language, "
            "subject (fann), school of thought (maslak), Hijri century, source, section, or author."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "free-text search query (title, author, keyword)"},
                "lang": {"type": "string", "enum": ["ur", "ar", "en", "hi"], "default": "ur"},
                "fann": {"type": "string", "description": "subject key, e.g. fiqh, tafsir, hadith, aqaid, other"},
                "maslak": {"type": "string", "description": "ahlesunnat | deobandi | ahlehadith | shia | qadiani | ghair_muslim | other | none"},
                "century": {"type": "string", "description": "Hijri century integer, or 'none' for unknown"},
                "source": {"type": "string", "description": "source key, e.g. archive, telegram, kitabosunnat"},
                "section": {"type": "string", "enum": ["darsiyat", "makhtutat", "taaruf"]},
                "author": {"type": "string", "description": "exact author display name"},
                "sort": {"type": "string", "enum": ["relevance", "downloads", "title", "newest", "oldest", "century"], "default": "relevance"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
                "offset": {"type": "integer", "minimum": 0, "default": 0}
            }
        }
    },
    {
        "name": "get_book",
        "description": "Fetch a single catalog record (plus other copies/volumes of the same work) by language and book_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lang": {"type": "string", "default": "ur"},
                "book_id": {"type": "string", "description": "book_id from search results (record id)"}
            },
            "required": ["book_id"]
        }
    },
    {
        "name": "get_stats",
        "description": "Return catalog metadata: update date, language counts, subject/school/section summaries.",
        "inputSchema": {"type": "object", "properties": {}}
    },
    {
        "name": "list_filters",
        "description": "List available filter values and counts for a language.",
        "inputSchema": {
            "type": "object",
            "properties": {"lang": {"type": "string", "default": "ur"}}
        }
    },
    {
        "name": "list_authors",
        "description": "List authors with book counts, optionally filtered by substring.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lang": {"type": "string", "default": "ur"},
                "q": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 50}
            }
        }
    },
    {
        "name": "get_author",
        "description": "Get a curated author profile (maslak, death year, works, variants) and their books in a language.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "author display name or curated variant"},
                "lang": {"type": "string", "default": "ur"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 100},
                "offset": {"type": "integer", "minimum": 0, "default": 0}
            },
            "required": ["name"]
        }
    },
    {
        "name": "search_library",
        "description": "Full-text search inside the ingested library pages (Meilisearch index), returning matching books and snippets.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "search query text"},
                "lang": {"type": "string", "enum": ["ur", "ar", "en", "hi"], "description": "optional language filter"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}
            },
            "required": ["q"]
        }
    },
    {
        "name": "get_library_book",
        "description": "Fetch an ingested library book's metadata (title, author, page_count, source) by language and book_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lang": {"type": "string", "enum": ["ur", "ar", "en", "hi"], "default": "ur"},
                "book_id": {"type": "string", "description": "library book_id"}
            },
            "required": ["book_id"]
        }
    },
    {
        "name": "get_library_page",
        "description": "Read one page of an ingested library book, including its extracted text and navigation metadata.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lang": {"type": "string", "enum": ["ur", "ar", "en", "hi"], "default": "ur"},
                "book_id": {"type": "string", "description": "library book_id"},
                "page": {"type": "integer", "minimum": 1, "default": 1}
            },
            "required": ["book_id"]
        }
    },
    {
        "name": "get_daily_reading",
        "description": "Return the deterministic daily reading selection (book, page, text, attribution) for a language and date.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lang": {"type": "string", "enum": ["ur", "ar", "en", "hi"], "default": "ur"},
                "date": {"type": "string", "description": "date in YYYY-MM-DD format (default today)"}
            }
        }
    },
    {
        "name": "list_podcast_episodes",
        "description": "List generated daily podcast episodes, optionally filtered by language and voice gender.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "lang": {"type": "string", "enum": ["ur", "ar", "en", "hi"]},
                "gender": {"type": "string", "enum": ["male", "female"]}
            }
        }
    },
    {
        "name": "export_notebook",
        "description": (
            "Export an ingested library book or a selection of books (markdown or JSON) as a NotebookLM "
            "source bundle including titles, authors, and page text."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "lang": {"type": "string", "enum": ["ur", "ar", "en", "hi"]},
                "book_id": {"type": "string", "description": "optional single library book_id"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50},
                "format": {"type": "string", "enum": ["markdown", "json"], "default": "markdown"}
            }
        }
    }
]

RESOURCES = [
    {
        "uri": "maktaba://catalog/stats",
        "name": "Catalog statistics",
        "description": "Catalog totals, language counts, and update metadata.",
        "mimeType": "application/json",
    },
    {
        "uri": "maktaba://library/books",
        "name": "Library books",
        "description": "Ingested library books metadata; supports ?lang= and ?limit= query parameters.",
        "mimeType": "application/json",
    },
    {
        "uri": "maktaba://podcast/daily",
        "name": "Daily reading",
        "description": "Deterministic daily reading; supports ?lang= and ?date= query parameters.",
        "mimeType": "application/json",
    },
]


class _EmptyLibrary:
    """Stand-in used when no library database is available."""

    available = False

    def count(self) -> int:
        return 0

    def keys(self, lang: str) -> set:
        return set()

    def list_books(self, lang: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        return []

    def get_book(self, lang: str, book_id: str) -> Optional[Dict[str, Any]]:
        return None

    def get_page(self, lang: str, book_id: str, page: int = 1) -> Optional[Dict[str, Any]]:
        return None


def _text_result(payload: Any, is_error: bool = False) -> Dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "isError": is_error,
    }


def _error_result(message: str, **extra: Any) -> Dict[str, Any]:
    payload: Dict[str, Any] = {"error": message}
    payload.update(extra)
    return _text_result(payload, is_error=True)


def _podcast_module():
    return importlib.import_module("maktaba.podcast")


def _search_fallback(library: Any, q: str, lang: Optional[str], limit: int) -> List[Dict[str, Any]]:
    if library is None:
        return []
    needle = q.casefold()
    langs = [lang] if lang else list(LANGUAGES)
    matches: List[Dict[str, Any]] = []
    per_lang = max(limit * 4, 50)
    for code in langs:
        try:
            books = library.list_books(code, limit=per_lang)
        except Exception:
            books = []
        for book in books:
            haystack = " ".join(
                str(book.get(key) or "")
                for key in ("book_id", "title", "author", "fann", "maslak", "source")
            ).casefold()
            if needle in haystack:
                matches.append({
                    "lang": book.get("lang", code),
                    "book_id": book.get("book_id"),
                    "title": book.get("title"),
                    "author": book.get("author"),
                    "fann": book.get("fann"),
                    "maslak": book.get("maslak"),
                    "century": book.get("century"),
                    "source": book.get("source"),
                    "page": 1,
                    "snippet": "",
                })
                if len(matches) >= limit:
                    return matches
    return matches


MAX_EXPORT_PAGES = 1000


def _export_notebook(
    library: Any,
    lang: Optional[str] = None,
    book_id: Optional[str] = None,
    limit: Any = 50,
    fmt: Optional[str] = "markdown",
) -> Dict[str, Any]:
    if library is None or not getattr(library, "available", True):
        raise RuntimeError("library is not available")
    fmt = (fmt or "markdown").lower()
    if fmt in ("md", "markdown"):
        fmt = "markdown"
    elif fmt != "json":
        raise ValueError("format must be markdown or json")
    try:
        limit = int(limit if limit not in (None, "") else 50)
    except (TypeError, ValueError):
        raise ValueError("limit must be an integer")
    limit = max(1, min(limit, 200))

    selected: List[Dict[str, Any]] = []
    if book_id:
        langs = [lang] if lang else list(LANGUAGES)
        for code in langs:
            book = library.get_book(code, str(book_id))
            if book:
                selected.append(book)
                break
        if not selected:
            raise ValueError(f"library book not found: {book_id}")
    else:
        if lang:
            selected = list(library.list_books(lang, limit=limit))
        else:
            remaining = limit
            for code in LANGUAGES:
                if remaining <= 0:
                    break
                got = list(library.list_books(code, limit=remaining))
                selected.extend(got)
                remaining -= len(got)
        selected = selected[:limit]

    bundle_books: List[Dict[str, Any]] = []
    page_total = 0
    for book in selected:
        code = book.get("lang") or lang or "ur"
        bid = book.get("book_id")
        page_count = int(book.get("page_count") or 0)
        pages: List[Dict[str, Any]] = []
        for page_no in range(1, min(page_count, MAX_EXPORT_PAGES - page_total) + 1):
            try:
                page_data = library.get_page(code, bid, page_no)
            except ValueError:
                break
            if page_data is None:
                break
            pages.append({"page": page_data.get("page", page_no), "text": page_data.get("text") or ""})
        page_total += len(pages)
        bundle_books.append({
            "lang": code,
            "book_id": bid,
            "title": book.get("title") or "",
            "author": book.get("author") or "",
            "fann": book.get("fann") or "",
            "maslak": book.get("maslak") or "",
            "century": book.get("century"),
            "source": book.get("source") or "",
            "page_count": page_count,
            "pages": pages,
        })

    if fmt == "markdown":
        lines: List[str] = ["# Al-Maktaba Notebook Source Bundle", ""]
        if lang:
            lines.append(f"Language: {lang}")
            lines.append("")
        for book in bundle_books:
            lines.append(f"## {book['title'] or book['book_id']}")
            lines.append("")
            lines.append(f"- Language: {book['lang']}")
            lines.append(f"- Book ID: {book['book_id']}")
            lines.append(f"- Author: {book['author'] or 'Unknown'}")
            if book.get("fann"):
                lines.append(f"- Subject: {book['fann']}")
            lines.append(f"- Pages: {len(book['pages'])}")
            lines.append("")
            for page in book["pages"]:
                lines.append(f"### Page {page['page']}")
                lines.append("")
                lines.append(page["text"] or "")
                lines.append("")
            lines.append("---")
            lines.append("")
        content: Any = "\n".join(lines).rstrip() + "\n"
    else:
        content = {
            "lang": lang,
            "book_id": book_id,
            "book_count": len(bundle_books),
            "page_count": page_total,
            "books": bundle_books,
        }

    return {
        "format": fmt,
        "lang": lang,
        "book_id": book_id,
        "book_count": len(bundle_books),
        "page_count": page_total,
        "content": content,
    }


def call_tool(
    catalog: Catalog,
    name: str,
    args: Optional[Dict[str, Any]],
    library: Any = None,
    search: Any = None,
) -> Dict[str, Any]:
    args = args or {}
    if name == "search_books":
        q = args.get("q") or None
        sort = args.get("sort") or ("relevance" if q else "downloads")
        result = catalog.search(
            lang=args.get("lang") or "ur",
            q=q,
            fann=args.get("fann") or None,
            maslak=args.get("maslak") or None,
            century=args.get("century"),
            source=args.get("source") or None,
            section=args.get("section") or None,
            author=args.get("author") or None,
            sort=sort,
            limit=args.get("limit", 20),
            offset=args.get("offset", 0),
        )
        return _text_result(result)
    if name == "get_book":
        lang = args.get("lang") or "ur"
        book_id = args.get("book_id") or args.get("id")
        if not book_id:
            raise ValueError("get_book requires book_id")
        book = catalog.get_book(lang, str(book_id))
        if book is None:
            return _text_result({"error": "book not found", "lang": lang, "book_id": book_id}, is_error=True)
        return _text_result(book)
    if name == "get_stats":
        return _text_result(catalog.stats())
    if name == "list_filters":
        return _text_result(catalog.filters(args.get("lang") or "ur"))
    if name == "list_authors":
        return _text_result({
            "lang": args.get("lang") or "ur",
            "authors": catalog.authors(
                args.get("lang") or "ur",
                args.get("q") or None,
                args.get("limit", 50),
            ),
        })
    if name == "get_author":
        author_name = args.get("name")
        if not author_name:
            raise ValueError("get_author requires name")
        author = catalog.get_author(
            str(author_name),
            lang=args.get("lang") or "ur",
            limit=args.get("limit", 100),
            offset=args.get("offset", 0),
        )
        if author is None:
            return _text_result({"error": "author not found", "name": author_name}, is_error=True)
        return _text_result(author)

    if name == "search_library":
        q = (args.get("q") or "").strip()
        if not q:
            raise ValueError("search_library requires q")
        lang = args.get("lang") or None
        if lang == "":
            lang = None
        try:
            limit = int(args.get("limit", 20))
        except (TypeError, ValueError):
            raise ValueError("limit must be an integer")
        limit = max(1, min(limit, 100))
        if search is not None:
            try:
                results = search.search_books(q, lang=lang, limit=limit)
                return _text_result({
                    "query": q,
                    "lang": lang,
                    "total": len(results),
                    "results": results,
                    "source": "search",
                })
            except Exception as exc:
                if library is None:
                    return _error_result(str(exc), query=q, lang=lang)
        if library is None:
            raise RuntimeError("search backend and library are unavailable")
        results = _search_fallback(library, q, lang, limit)
        return _text_result({
            "query": q,
            "lang": lang,
            "total": len(results),
            "results": results,
            "source": "library_metadata",
        })

    if name == "get_library_book":
        if library is None:
            raise RuntimeError("library is not available")
        lang = args.get("lang") or "ur"
        book_id = args.get("book_id") or args.get("id")
        if not book_id:
            raise ValueError("get_library_book requires book_id")
        book = library.get_book(lang, str(book_id))
        if book is None:
            return _text_result({"error": "library book not found", "lang": lang, "book_id": book_id}, is_error=True)
        return _text_result(book)

    if name == "get_library_page":
        if library is None:
            raise RuntimeError("library is not available")
        lang = args.get("lang") or "ur"
        book_id = args.get("book_id") or args.get("id")
        if not book_id:
            raise ValueError("get_library_page requires book_id")
        try:
            page = int(args.get("page", 1) or 1)
        except (TypeError, ValueError):
            raise ValueError("page must be an integer")
        data = library.get_page(lang, str(book_id), page)
        if data is None:
            return _text_result(
                {"error": "library page not found", "lang": lang, "book_id": book_id, "page": page},
                is_error=True,
            )
        return _text_result(data)

    if name == "get_daily_reading":
        podcast = _podcast_module()
        result = podcast.daily_reading(
            catalog,
            library if library is not None else _EmptyLibrary(),
            date_str=args.get("date") or None,
            lang=args.get("lang") or "ur",
        )
        return _text_result(result)

    if name == "list_podcast_episodes":
        podcast = _podcast_module()
        lang = args.get("lang") or None
        gender = args.get("gender") or None
        if lang is not None and lang not in LANGUAGES:
            raise ValueError(f"unsupported lang: {lang}")
        if gender is not None and gender not in GENDERS:
            raise ValueError(f"unsupported gender: {gender}")
        langs = [lang] if lang else list(LANGUAGES)
        genders = [gender] if gender else list(GENDERS)
        episodes: List[Dict[str, Any]] = []
        for code in langs:
            for voice_gender in genders:
                try:
                    items = podcast.list_episodes(code, voice_gender)
                except Exception:
                    if lang and gender:
                        raise
                    continue
                for item in items or []:
                    entry = dict(item)
                    entry.setdefault("lang", code)
                    entry.setdefault("gender", voice_gender)
                    episodes.append(entry)
        episodes.sort(key=lambda ep: (str(ep.get("date") or ""), str(ep.get("lang") or ""), str(ep.get("gender") or "")), reverse=True)
        return _text_result({"total": len(episodes), "episodes": episodes})

    if name == "export_notebook":
        fmt = args.get("format") or "markdown"
        result = _export_notebook(
            library,
            lang=args.get("lang") or None,
            book_id=args.get("book_id") or None,
            limit=args.get("limit", 50),
            fmt=fmt,
        )
        return _text_result(result)

    raise KeyError(f"unknown tool: {name}")


def _handle_message(
    message: Any,
    *,
    catalog: Catalog,
    library: Any = None,
    search: Any = None,
) -> Optional[Dict[str, Any]]:
    if not isinstance(message, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    method = message.get("method")
    req_id = message.get("id")
    params = message.get("params") or {}
    if not isinstance(params, dict):
        params = {}

    # Notifications have no id and must not receive a response.
    if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
        return None

    def ok(result: Any) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    def fail(code: int, text: str) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": text}}

    if method == "initialize":
        return ok({
            "protocolVersion": DEFAULT_PROTOCOL,
            "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
            "serverInfo": {"name": "al-maktaba-catalog", "version": __version__},
        })
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return fail(-32602, "arguments must be an object")
        if not name:
            return fail(-32602, "missing tool name")
        try:
            result = call_tool(catalog, name, arguments, library=library, search=search)
            return ok(result)
        except KeyError as exc:
            return fail(-32602, str(exc))
        except Exception as exc:
            return ok(_text_result({"error": str(exc)}, is_error=True))
    if method == "resources/list":
        return ok({"resources": RESOURCES})
    if method == "resources/read":
        uri = params.get("uri")
        if not uri or not isinstance(uri, str):
            return fail(-32602, "resources/read requires uri")
        try:
            contents = _read_resource(uri, catalog=catalog, library=library)
        except KeyError:
            return fail(-32602, f"unknown resource: {uri}")
        except Exception as exc:
            return fail(-32603, str(exc))
        return ok({"contents": contents})
    if method == "prompts/list":
        return ok({"prompts": []})
    if method == "shutdown":
        return ok({})
    return fail(-32601, f"method not found: {method}")


def _read_resource(uri: str, *, catalog: Catalog, library: Any = None) -> List[Dict[str, Any]]:
    parts = urlsplit(uri)
    if parts.scheme != "maktaba":
        raise KeyError(uri)
    route = f"{parts.netloc}/{parts.path.lstrip('/')}".rstrip("/")
    query = parse_qs(parts.query, keep_blank_values=True)

    def param(name: str, default: Optional[str] = None) -> Optional[str]:
        values = query.get(name)
        return values[0] if values else default

    if route == "catalog/stats":
        payload: Any = catalog.stats()
    elif route == "library/books":
        if library is None:
            raise RuntimeError("library is not available")
        lang = param("lang") or None
        try:
            limit = int(param("limit", "100") or "100")
        except ValueError:
            raise ValueError("limit must be an integer")
        payload = {"lang": lang, "books": library.list_books(lang, limit)}
    elif route == "podcast/daily":
        podcast = _podcast_module()
        payload = podcast.daily_reading(
            catalog,
            library if library is not None else _EmptyLibrary(),
            date_str=param("date") or None,
            lang=param("lang", "ur") or "ur",
        )
    else:
        raise KeyError(uri)
    return [{
        "uri": uri,
        "mimeType": "application/json",
        "text": json.dumps(payload, ensure_ascii=False),
    }]


def handle_rpc(
    payload: Dict[str, Any],
    *,
    catalog: Catalog,
    library: Any = None,
    search: Any = None,
) -> Optional[Dict[str, Any]]:
    """Handle one JSON-RPC 2.0 payload (HTTP or stdio transport)."""
    return _handle_message(payload, catalog=catalog, library=library, search=search)


class McpServer:
    def __init__(self, catalog: Catalog, library: Any = None, search: Any = None):
        self.catalog = catalog
        self.library = library
        self.search = search

    def handle(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return _handle_message(message, catalog=self.catalog, library=self.library, search=self.search)


def serve(db_path: str, library_path: Optional[str] = None) -> int:
    catalog = Catalog(db_path)
    library = None
    lib_path = library_path or os.environ.get("MAKTABA_LIBRARY_DB", DEFAULT_LIBRARY_DB)
    if lib_path and os.path.exists(lib_path):
        try:
            from maktaba.library import Library
            library = Library(lib_path)
        except Exception:
            library = None
    search = None
    try:
        from maktaba.search import get_search_client
        search = get_search_client()
    except Exception:
        search = None
    server = McpServer(catalog, library=library, search=search)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            response: Optional[Dict[str, Any]] = {
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": f"parse error: {exc}"},
            }
        else:
            try:
                response = server.handle(message)
            except Exception as exc:  # pragma: no cover
                response = {
                    "jsonrpc": "2.0",
                    "id": message.get("id") if isinstance(message, dict) else None,
                    "error": {"code": -32603, "message": f"internal error: {exc}"},
                }
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="MCP stdio connector for the Al-Maktaba catalog")
    parser.add_argument("--db", default=os.environ.get("MAKTABA_DB", "catalog.sqlite"))
    parser.add_argument("--library", default=os.environ.get("MAKTABA_LIBRARY_DB", DEFAULT_LIBRARY_DB))
    args = parser.parse_args(argv)
    try:
        return serve(args.db, library_path=args.library)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
