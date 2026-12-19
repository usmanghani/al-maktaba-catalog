#!/usr/bin/env python3
"""MCP (stdio) connector for the Al-Maktaba catalog.

Speaks newline-delimited JSON-RPC 2.0 on stdin/stdout. Exposes tools:
  - search_books
  - get_book
  - get_stats
  - list_filters
  - list_authors

Run:
  python3 mcp/server.py --db catalog.sqlite
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from maktaba.catalog import Catalog  # noqa: E402
from maktaba import __version__  # noqa: E402

DEFAULT_PROTOCOL = "2024-11-05"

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
    }
]


def _text_result(payload: Any, is_error: bool = False) -> Dict[str, Any]:
    return {
        "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        "isError": is_error,
    }


def call_tool(catalog: Catalog, name: str, args: Optional[Dict[str, Any]]) -> Dict[str, Any]:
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
    raise KeyError(f"unknown tool: {name}")


class McpServer:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog

    def handle(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = message.get("method")
        req_id = message.get("id")
        params = message.get("params") or {}

        # Notifications have no id and must not receive a response.
        if req_id is None and isinstance(method, str) and method.startswith("notifications/"):
            return None

        def ok(result: Any) -> Dict[str, Any]:
            return {"jsonrpc": "2.0", "id": req_id, "result": result}

        def fail(code: int, text: str) -> Dict[str, Any]:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": text}}

        if method == "initialize":
            requested = params.get("protocolVersion") if isinstance(params, dict) else None
            return ok({
                "protocolVersion": requested or DEFAULT_PROTOCOL,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "al-maktaba-catalog", "version": __version__},
            })
        if method == "ping":
            return ok({})
        if method == "tools/list":
            return ok({"tools": TOOLS})
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            try:
                result = call_tool(self.catalog, name, arguments)
                return ok(result)
            except KeyError as exc:
                return fail(-32602, str(exc))
            except ValueError as exc:
                return ok(_text_result({"error": str(exc)}, is_error=True))
        if method in ("resources/list", "prompts/list"):
            return ok({"resources": []} if method == "resources/list" else {"prompts": []})
        if method == "shutdown":
            return ok({})
        return fail(-32601, f"method not found: {method}")


def serve(db_path: str) -> int:
    catalog = Catalog(db_path)
    server = McpServer(catalog)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            response: Dict[str, Any] = {
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32700, "message": f"parse error: {exc}"},
            }
        else:
            if not isinstance(message, dict):
                response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
            else:
                try:
                    response = server.handle(message)
                except Exception as exc:  # pragma: no cover
                    response = {
                        "jsonrpc": "2.0", "id": message.get("id"),
                        "error": {"code": -32603, "message": f"internal error: {exc}"},
                    }
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="MCP stdio connector for the Al-Maktaba catalog")
    parser.add_argument("--db", default=os.environ.get("MAKTABA_DB", "catalog.sqlite"))
    args = parser.parse_args(argv)
    try:
        return serve(args.db)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
