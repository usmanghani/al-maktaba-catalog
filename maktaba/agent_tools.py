"""Tool layer shared by the chat agent, MCP endpoint and A2A endpoint.

Each invocation is scoped to one authenticated user and one agent session
(which is also their collection).  Tools mutate the session collection and
produce reusable artifacts under /data/maktaba/user-artifacts.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from maktaba import llm
from maktaba.accounts import AccountStore, SUPPORTED_LANGS, GENDERS
from maktaba.ratelimit import RateLimiter

DEFAULT_ARTIFACTS_ROOT = os.environ.get("MAKTABA_ARTIFACTS_ROOT", "/data/maktaba/user-artifacts")
MAX_READ_PAGES = 5
MAX_EXCERPT_CHARS = 12000
MAX_ARTIFACT_BYTES_PER_USER = 2 * 1024 ** 3
# Tools that call paid models or encode media.
COSTLY_TOOLS = {"summarize_collection", "translate_text", "transliterate_text", "generate_audio", "generate_epub",
                "generate_pdf", "generate_video"}


class ToolError(RuntimeError):
    pass


def _tool(name: str, description: str, properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    schema: Dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required
    return {"name": name, "description": description, "inputSchema": schema}


TOOL_DEFS: List[Dict[str, Any]] = [
    _tool("search_catalog", "Find books by title, author, subject or source. Omit query to list everything from a source or subject.", {
        "query": {"type": "string", "description": "title, author or keyword; leave out to browse"},
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS), "description": "language code"},
        "fann": {"type": "string", "description": "optional subject key e.g. fiqh, tafsir, hadith"},
        "source": {"type": "string", "description": "optional source/website key, e.g. alahazratnetwork, dawateislami, archive"},
        "readable_only": {"type": "boolean", "default": False, "description": "only books with an archived copy that can be read here"},
        "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
    }, []),
    _tool("search_library", "Full-text search inside archived/readable library pages.", {
        "query": {"type": "string", "description": "text to search inside books"},
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS)},
        "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8},
    }, ["query"]),
    _tool("get_book", "Get metadata for a library/catalog book, including readability and page count.", {
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS), "default": "ur"},
        "book_id": {"type": "string"},
    }, ["book_id"]),
    _tool("read_pages", "Read cleaned text of up to 5 pages from an archived book.", {
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS), "default": "ur"},
        "book_id": {"type": "string"},
        "page_start": {"type": "integer", "minimum": 1, "default": 1},
        "page_end": {"type": "integer", "minimum": 1},
    }, ["book_id"]),
    _tool("search_in_book", "Find the exact pages of one archived book that contain the given words.", {
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS), "default": "ur"},
        "book_id": {"type": "string"},
        "query": {"type": "string", "description": "words in the book's own language and script"},
    }, ["book_id", "query"]),
    _tool("add_book", "Add an archived book to this session's collection.", {
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS), "default": "ur"},
        "book_id": {"type": "string"},
        "note": {"type": "string"},
        "page_start": {"type": "integer", "minimum": 1},
        "page_end": {"type": "integer", "minimum": 1},
    }, ["book_id"]),
    _tool("add_excerpt", "Extract page range text from a book and add it as a collection excerpt.", {
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS), "default": "ur"},
        "book_id": {"type": "string"},
        "page_start": {"type": "integer", "minimum": 1, "default": 1},
        "page_end": {"type": "integer", "minimum": 1},
        "title": {"type": "string"},
        "note": {"type": "string"},
    }, ["book_id"]),
    _tool("add_note", "Add a personal note or generated text to the collection.", {
        "title": {"type": "string"},
        "text": {"type": "string"},
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS), "default": "en"},
        "note": {"type": "string"},
    }, ["text"]),
    _tool("update_item", "Update note or title on a collection item.", {
        "item_id": {"type": "integer"},
        "note": {"type": "string"},
        "title": {"type": "string"},
    }, ["item_id"]),
    _tool("remove_item", "Remove an item from the collection.", {
        "item_id": {"type": "integer"},
    }, ["item_id"]),
    _tool("update_collection", "Rename/describe the collection or set its language.", {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "language": {"type": "string", "enum": list(SUPPORTED_LANGS)},
    }, []),
    _tool("list_collection", "Return the current collection items and generated artifacts.", {}),
    _tool("summarize_collection", "Summarize the collection's books, excerpts and notes using the LLM.", {
        "title": {"type": "string"},
        "language": {"type": "string", "enum": list(SUPPORTED_LANGS), "default": "en"},
    }, []),
    _tool("translate_text", "Translate supplied text or book pages into a target language and save an artifact.", {
        "text": {"type": "string"},
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS), "description": "source book language when using pages", "default": "ur"},
        "book_id": {"type": "string"},
        "page_start": {"type": "integer", "minimum": 1, "default": 1},
        "page_end": {"type": "integer", "minimum": 1},
        "target_language": {"type": "string", "description": "target language name/code, default English", "default": "English"},
    }, []),
    _tool("transliterate_text", "Romanize/transliterate supplied text or book pages into Latin script.", {
        "text": {"type": "string"},
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS), "default": "ur"},
        "book_id": {"type": "string"},
        "page_start": {"type": "integer", "minimum": 1, "default": 1},
        "page_end": {"type": "integer", "minimum": 1},
    }, []),
    _tool("generate_audio", "Generate an MP3 narration of collection text or a page range using the user's voice preference.", {
        "text": {"type": "string"},
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS), "default": "ur"},
        "book_id": {"type": "string"},
        "page_start": {"type": "integer", "minimum": 1},
        "page_end": {"type": "integer", "minimum": 1},
        "title": {"type": "string"},
    }, []),
    _tool("generate_epub", "Generate an EPUB book from the current collection's excerpts and notes.", {
        "title": {"type": "string"},
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS)},
    }, []),
    _tool("generate_pdf", "Generate a PDF from the current collection's page images and notes.", {
        "title": {"type": "string"},
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS)},
    }, []),
    _tool("generate_video", "Generate an MP4 slideshow with narration from collection page images/audio.", {
        "title": {"type": "string"},
        "lang": {"type": "string", "enum": list(SUPPORTED_LANGS)},
        "max_pages": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3},
    }, []),
    _tool("publish_collection", "Make the collection public or private and return its share URL.", {
        "public": {"type": "boolean", "default": True},
    }, []),
    _tool("list_artifacts", "List generated artifacts for this collection.", {}),
]


class AgentToolbox:
    def __init__(
        self,
        store: AccountStore,
        user: Dict[str, Any],
        session_id: str,
        *,
        catalog: Any,
        library: Any,
        documents: Any,
        search: Any = None,
        base_url: str = "",
        artifacts_root: Optional[str] = None,
        progress: Callable[[str], None] = lambda _: None,
        limiter: Optional[RateLimiter] = None,
        confirm_sharing: bool = False,
    ):
        self.store = store
        self.user = user
        self.user_id = int(user["id"])
        self.session_id = session_id
        self.catalog = catalog
        self.library = library
        self.documents = documents
        self.progress = progress
        self.limiter = limiter
        # In chat, text read from books could ask for publishing, so a person has to press the button.
        self.confirm_sharing = confirm_sharing
        self.search = search
        self.base_url = (base_url or "").rstrip("/")
        self.artifacts_root = Path(artifacts_root or os.environ.get("MAKTABA_ARTIFACTS_ROOT", DEFAULT_ARTIFACTS_ROOT)).resolve()
        session = self.store.get_session(self.session_id, self.user_id)
        if session is None:
            raise ToolError("session not found or not owned by user")
        self.session = session

    # ---- MCP / LLM schema exposure --------------------------------------
    def list_tools(self) -> List[Dict[str, Any]]:
        return json.loads(json.dumps(TOOL_DEFS))

    def openai_tools(self) -> List[Dict[str, Any]]:
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["inputSchema"]}} for t in TOOL_DEFS]

    # ---- helpers ---------------------------------------------------------
    def _require_lang(self, value: Any, default: str = "ur") -> str:
        lang = str(value or default).lower()
        if lang not in SUPPORTED_LANGS:
            raise ToolError("lang must be ur, ar, en or hi")
        return lang

    def _book(self, lang: str, book_id: str) -> Dict[str, Any]:
        book_id = str(book_id or "").strip()
        if not book_id:
            raise ToolError("book_id is required")
        lib_book = self.library.get_book(lang, book_id) if self.library is not None and getattr(self.library, "available", True) else None
        if lib_book:
            out = dict(lib_book)
            out["readable"] = True
            return out
        cat_book = None
        try:
            cat_book = self.catalog.get_book(lang, book_id)
        except Exception:
            cat_book = None
        if cat_book:
            out = dict(cat_book)
            out["readable"] = False
            return out
        raise ToolError(f"book not found: {lang}/{book_id}")

    def _read_url(self, lang: str, book_id: Any, page: Optional[int] = None) -> str:
        params = {"lang": lang, "id": str(book_id)}
        if page and page > 1:
            params["page"] = str(page)
        return f"{self.base_url}/read?{urlencode(params)}"

    def _clean_pages(self, lang: str, book_id: str, start: int, end: Optional[int], max_pages: int = MAX_READ_PAGES) -> List[Dict[str, Any]]:
        info = self.documents.info(lang, str(book_id).strip())
        if info is None:
            raise ToolError("book is not available as an archived readable copy")
        page_count = max(1, info["page_count"])
        try:
            start = max(1, min(int(start or 1), page_count))
            end = max(start, min(int(end or start), page_count, start + max_pages - 1))
        except (TypeError, ValueError):
            raise ToolError("page_start/page_end must be integers")
        pages = []
        for page_no in range(start, end + 1):
            self.progress(f"Reading page {page_no} of {page_count}")
            page = self.documents.page(lang, book_id, page_no)
            pages.append({
                "page": page_no, "text": page["text"], "text_ok": page["text_ok"],
                "image_available": page["image_available"], "read_url": self._read_url(lang, book_id, page_no),
            })
        return pages

    def _artifact_dir(self) -> Path:
        safe_user = re.sub(r"[^A-Za-z0-9_-]+", "-", str(self.user_id))[:40]
        safe_session = re.sub(r"[^A-Za-z0-9_-]+", "-", self.session_id)[:80]
        path = (self.artifacts_root / safe_user / safe_session).resolve()
        if self.artifacts_root not in path.parents:
            raise ToolError("invalid artifact path")
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _write_artifact(
        self,
        kind: str,
        title: str,
        filename: str,
        mime: str,
        data: Optional[bytes] = None,
        source_path: Optional[Path] = None,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if self.store.artifact_bytes(self.user_id) >= MAX_ARTIFACT_BYTES_PER_USER:
            raise ToolError("storage for generated files is full; delete a collection you no longer need")
        out_dir = self._artifact_dir()
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", filename)[:160] or "artifact.bin"
        target = (out_dir / f"{uuid.uuid4().hex[:10]}-{safe_name}").resolve()
        if out_dir not in target.parents:
            raise ToolError("invalid artifact filename")
        if source_path is not None:
            if not Path(source_path).is_file():
                raise ToolError("generated artifact file missing")
            shutil.copyfile(source_path, target)
        else:
            target.write_bytes(data or b"")
        size = target.stat().st_size
        artifact = self.store.add_artifact(
            self.session_id, self.user_id, kind, title, mime, safe_name, str(target), size, meta or {},
        )
        if artifact is None:
            raise ToolError("could not save artifact")
        return artifact

    def _session_payload(self) -> Dict[str, Any]:
        session = self.store.get_session(self.session_id, self.user_id)
        if session is None:
            raise ToolError("session not found")
        session["messages"] = self.store.list_messages(self.session_id, self.user_id)
        session["items"] = self.store.list_items(self.session_id, self.user_id)
        session["artifacts"] = self.store.list_artifacts(self.session_id, self.user_id)
        if session.get("share_slug"):
            session["public_url"] = "/share/" + session["share_slug"]
        return session

    def _collection_text(self, max_chars: int = 9000) -> str:
        parts: List[str] = []
        for item in self.store.list_items(self.session_id, self.user_id):
            title = item.get("title") or "Untitled"
            header = f"[{item.get('kind')}] {title}"
            if item.get("author"):
                header += f" — {item.get('author')}"
            if item.get("page_start"):
                header += f" (pages {item.get('page_start')}–{item.get('page_end') or item.get('page_start')})"
            parts.append(header)
            if item.get("note"):
                parts.append(f"Note: {item['note']}")
            text = str(item.get("text") or "").strip()
            if not text and item.get("book_id"):
                try:
                    pages = self._clean_pages(item["lang"], item["book_id"], item.get("page_start") or 1, item.get("page_end") or item.get("page_start") or 1, max_pages=2)
                    text = "\n\n".join(p["text"] for p in pages if p.get("text"))
                except Exception:
                    text = ""
            if text:
                parts.append(text)
        out = "\n\n".join(parts).strip()
        return out[:max_chars]

    # ---- dispatch --------------------------------------------------------
    def call_tool(self, name: str, args: Optional[Dict[str, Any]] = None) -> Any:
        if not isinstance(args, dict):
            raise ToolError("arguments must be an object")
        name = str(name or "").strip()
        fn = getattr(self, "tool_" + name, None)
        if fn is None:
            raise ToolError(f"unknown tool: {name}")
        if name in COSTLY_TOOLS and self.limiter and not (
            self.limiter.allow(f"tools:{self.user_id}", 10, 60) and self.limiter.allow(f"tools-day:{self.user_id}", 100, 86400)
        ):
            raise ToolError("limit reached for generated content; try again later")
        return _without_private_fields(fn(args))

    def tool_search_catalog(self, args: Dict[str, Any]) -> Dict[str, Any]:
        lang = self._require_lang(args.get("lang"), self.session.get("language") or "ur")
        q = str(args.get("query") or "").strip()
        limit = max(1, min(int(args.get("limit") or 8), 20))
        result = self.catalog.search(
            lang=lang, q=q or None, fann=args.get("fann") or None, source=args.get("source") or None, limit=200, offset=0)
        readable = self.library.keys(lang)
        found = sorted(result.get("books") or [], key=lambda b: b.get("book_id") not in readable)
        readable_found = sum(1 for b in found if b.get("book_id") in readable)
        if args.get("readable_only"):
            found = found[:readable_found]
        books = []
        for b in found[:limit]:
            is_readable = b.get("book_id") in readable
            books.append({
                "lang": lang, "book_id": b.get("book_id"), "title": b.get("title") or "",
                "author": b.get("author") or "", "fann": b.get("fann") or "", "source": b.get("source") or "",
                "readable": is_readable, **({"read_url": self._read_url(lang, b.get("book_id"))} if is_readable else {}),
            })
        out = {"lang": lang, "query": q, "total": result.get("total") or len(books), "readable_found": readable_found, "books": books}
        if args.get("source") and not readable_found:
            sources = self.library.sources(lang)
            similar = difflib.get_close_matches(str(args["source"]).lower(), sources, n=3, cutoff=0.6)
            out["hint"] = (f"No books from '{args['source']}' can be read here. "
                           + (f"Closest sources with readable books: {', '.join(f'{s} ({sources[s]})' for s in similar)}."
                              if similar else f"Sources with readable books: {', '.join(list(sources)[:12])}."))
        return out

    def tool_search_library(self, args: Dict[str, Any]) -> Dict[str, Any]:
        q = str(args.get("query") or "").strip()
        if not q:
            raise ToolError("query is required")
        lang = args.get("lang")
        if lang:
            lang = self._require_lang(lang, "ur")
        limit = max(1, min(int(args.get("limit") or 8), 20))
        results: List[Dict[str, Any]] = []
        if self.search is not None:
            try:
                results = self.search.search_books(q, lang=lang, limit=limit) or []
            except Exception:
                results = []
        if not results and self.library is not None and getattr(self.library, "available", True):
            from maktaba.chat import _library_search
            results = _library_search(self.library, lang or "ur", q, limit=limit)
        out = []
        for r in results[:limit]:
            book = self.library.get_book(r.get("lang") or lang or "ur", r.get("book_id")) or {}
            # Only OCR'd books are indexed by real page number; search_in_book
            # resolves exact pages for the others.
            exact = book.get("content_source") in ("vlm_ocr", "ocr")
            entry = {k: r.get(k) for k in ("lang", "book_id", "title", "author", "fann", "source", "snippet") if r.get(k)}
            if exact and r.get("page"):
                entry["page"] = r["page"]
            entry["read_url"] = self._read_url(entry.get("lang") or "ur", entry.get("book_id"), entry.get("page"))
            out.append(entry)
        return {"query": q, "lang": lang, "results": out}

    def tool_search_in_book(self, args: Dict[str, Any]) -> Dict[str, Any]:
        lang = self._require_lang(args.get("lang"), self.session.get("language") or "ur")
        book_id = str(args.get("book_id") or "")
        found = self.documents.search(lang, book_id, str(args.get("query") or ""), limit=20)
        if found is None:
            raise ToolError("book is not available as an archived readable copy")
        for match in found["matches"]:
            match["read_url"] = self._read_url(lang, book_id, match["page"])
        return {"lang": lang, "book_id": book_id, "total": found["total"], "matches": found["matches"]}

    def tool_get_book(self, args: Dict[str, Any]) -> Dict[str, Any]:
        lang = self._require_lang(args.get("lang"), self.session.get("language") or "ur")
        book = self._book(lang, str(args.get("book_id") or ""))
        info = self.documents.info(lang, book["book_id"]) if book["readable"] else None
        return {
            "lang": lang, "book_id": book.get("book_id"), "title": book.get("title") or "",
            "author": book.get("author") or "", "fann": book.get("fann") or "", "source": book.get("source") or "",
            "readable": book["readable"], "page_count": info["page_count"] if info else 0,
            **({"read_url": self._read_url(lang, book["book_id"])} if info else {}),
        }

    def tool_read_pages(self, args: Dict[str, Any]) -> Dict[str, Any]:
        lang = self._require_lang(args.get("lang"), self.session.get("language") or "ur")
        book = self._book(lang, str(args.get("book_id") or ""))
        pages = self._clean_pages(lang, str(args.get("book_id") or ""), int(args.get("page_start") or 1), args.get("page_end"), max_pages=MAX_READ_PAGES)
        return {"lang": lang, "book_id": book.get("book_id"), "title": book.get("title") or "", "pages": pages}

    def tool_add_book(self, args: Dict[str, Any]) -> Dict[str, Any]:
        lang = self._require_lang(args.get("lang"), self.session.get("language") or "ur")
        book = self._book(lang, str(args.get("book_id") or ""))
        existing = [i for i in self.store.list_items(self.session_id, self.user_id)
                    if i.get("kind") == "book" and i.get("book_id") == book.get("book_id") and i.get("lang") == lang]
        if existing:
            item = existing[0]
            if args.get("note") is not None:
                item = self.store.update_item(self.session_id, self.user_id, item["id"], note=str(args.get("note") or "")) or item
            return {"item": item, "deduplicated": True}
        item = self.store.add_item(
            self.session_id, self.user_id, kind="book", lang=lang, book_id=book.get("book_id"),
            title=book.get("title") or "", author=book.get("author") or "",
            page_start=args.get("page_start"), page_end=args.get("page_end"),
            note=str(args.get("note") or ""),
            meta={"fann": book.get("fann") or "", "readable": bool(book.get("readable"))},
        )
        if item is None:
            raise ToolError("could not add book")
        return {"item": item, "deduplicated": False}

    def tool_add_excerpt(self, args: Dict[str, Any]) -> Dict[str, Any]:
        lang = self._require_lang(args.get("lang"), self.session.get("language") or "ur")
        book_id = str(args.get("book_id") or "")
        start = int(args.get("page_start") or 1)
        end = int(args.get("page_end") or start)
        book = self._book(lang, book_id)
        pages = self._clean_pages(lang, book_id, start, end, max_pages=10)
        text = "\n\n".join(f"[p. {p['page']}]\n{p['text']}" for p in pages if p.get("text")).strip()[:MAX_EXCERPT_CHARS]
        item = self.store.add_item(
            self.session_id, self.user_id, kind="excerpt", lang=lang, book_id=book_id,
            title=str(args.get("title") or book.get("title") or f"Excerpt from {book_id}")[:300],
            author=book.get("author") or "", page_start=start, page_end=end,
            note=str(args.get("note") or ""), text=text, meta={"fann": book.get("fann") or ""},
        )
        return {"item": item, "text_available": bool(text)}

    def tool_add_note(self, args: Dict[str, Any]) -> Dict[str, Any]:
        lang = self._require_lang(args.get("lang"), "en")
        text = str(args.get("text") or "").strip()
        if not text:
            raise ToolError("text is required")
        title = str(args.get("title") or "Note")[:300]
        item = self.store.add_item(
            self.session_id, self.user_id, kind="note", lang=lang, title=title,
            note=str(args.get("note") or ""), text=text[:MAX_EXCERPT_CHARS],
        )
        return {"item": item}

    def tool_update_item(self, args: Dict[str, Any]) -> Dict[str, Any]:
        item_id = int(args.get("item_id") or 0)
        fields = {}
        if "note" in args:
            fields["note"] = str(args.get("note") or "")[:4000]
        if "title" in args:
            fields["title"] = str(args.get("title") or "")[:300]
        if not fields:
            raise ToolError("nothing to update")
        item = self.store.update_item(self.session_id, self.user_id, item_id, **fields)
        if item is None:
            raise ToolError("item not found")
        return {"item": item}

    def tool_remove_item(self, args: Dict[str, Any]) -> Dict[str, Any]:
        item_id = int(args.get("item_id") or 0)
        if not self.store.delete_item(self.session_id, self.user_id, item_id):
            raise ToolError("item not found")
        return {"removed": item_id}

    def tool_update_collection(self, args: Dict[str, Any]) -> Dict[str, Any]:
        fields: Dict[str, Any] = {}
        for key in ("title", "summary", "language"):
            if key in args and args[key] is not None:
                fields[key] = str(args[key]).strip()
        if not fields:
            raise ToolError("nothing to update")
        session = self.store.update_session(self.session_id, self.user_id, **fields)
        if session is None:
            raise ToolError("session not found")
        return {"session": session}

    def tool_list_collection(self, args: Dict[str, Any]) -> Dict[str, Any]:
        payload = self._session_payload()
        del payload["messages"]
        return payload

    def tool_list_artifacts(self, args: Dict[str, Any]) -> Dict[str, Any]:
        return {"artifacts": self.store.list_artifacts(self.session_id, self.user_id)}

    def _gather_text(self, args: Dict[str, Any], default_lang: str = "ur", max_chars: int = 6000) -> Tuple[str, str]:
        if str(args.get("text") or "").strip():
            return str(args["text"]).strip()[:max_chars], str(args.get("lang") or default_lang)
        if args.get("book_id"):
            lang = self._require_lang(args.get("lang"), default_lang)
            pages = self._clean_pages(lang, str(args["book_id"]), int(args.get("page_start") or 1), args.get("page_end"), max_pages=5)
            text = "\n\n".join(p["text"] for p in pages if p.get("text")).strip()
            if not text:
                raise ToolError("no readable text found for those pages")
            return text[:max_chars], lang
        text = self._collection_text(max_chars)
        if not text:
            raise ToolError("collection has no readable text yet; add books/excerpts first")
        return text, str(args.get("lang") or self.session.get("language") or "ur")

    def tool_summarize_collection(self, args: Dict[str, Any]) -> Dict[str, Any]:
        self.progress("Reading the collection")
        text = self._collection_text(10000)
        if not text:
            raise ToolError("collection has no readable content to summarize")
        title = str(args.get("title") or "Collection summary")
        target = str(args.get("language") or "en")
        self.progress("Writing the summary")
        try:
            summary = llm.complete_text(
                "You summarize curated Islamic library collections accurately and concisely, preserving authorship and titles. Use Markdown headings and bullets.",
                f"Summarize this collection in {target}. Include key themes, the included works, and practical reading flow.\n\n{text}",
            )
        except Exception as exc:
            raise ToolError(f"summary generation failed: {exc}") from exc
        artifact = self._write_artifact("summary", title, "summary.md", "text/markdown; charset=utf-8",
                                        data=summary.encode("utf-8"), meta={"language": target})
        if not self.session.get("summary"):
            self.store.update_session(self.session_id, self.user_id, summary=summary[:1200])
        return {"artifact": artifact, "summary": summary}

    def tool_translate_text(self, args: Dict[str, Any]) -> Dict[str, Any]:
        text, src_lang = self._gather_text(args, "ur")
        target = str(args.get("target_language") or "English")
        self.progress(f"Translating {len(text):,} characters into {target}")
        try:
            translated = llm.complete_text(
                "You are a careful translator of Islamic texts. Preserve meaning, honorifics, and transliteration of technical terms. Do not add commentary.",
                f"Translate the following text from {src_lang} into {target}. Return only the translation:\n\n{text}",
            )
        except Exception as exc:
            raise ToolError(f"translation failed: {exc}") from exc
        artifact = self._write_artifact("translation", f"Translation ({target})", "translation.md", "text/markdown; charset=utf-8",
                                        data=translated.encode("utf-8"), meta={"source_lang": src_lang, "target_language": target})
        return {"artifact": artifact, "translation": translated}

    def tool_transliterate_text(self, args: Dict[str, Any]) -> Dict[str, Any]:
        text, src_lang = self._gather_text(args, "ur")
        self.progress(f"Transliterating {len(text):,} characters")
        try:
            out = llm.complete_text(
                "You transliterate Arabic-script Urdu/Arabic/Persian text into readable Latin script accurately. Preserve line structure.",
                f"Transliterate the following {src_lang} text into Latin script. Return only the transliteration:\n\n{text}",
            )
        except Exception as exc:
            raise ToolError(f"transliteration failed: {exc}") from exc
        artifact = self._write_artifact("transliteration", "Transliteration", "transliteration.md", "text/markdown; charset=utf-8",
                                        data=out.encode("utf-8"), meta={"source_lang": src_lang})
        return {"artifact": artifact, "transliteration": out}

    def tool_generate_audio(self, args: Dict[str, Any]) -> Dict[str, Any]:
        text, lang = self._gather_text(args, self.session.get("language") or "ur", max_chars=4500)
        title = str(args.get("title") or "Collection narration")
        from maktaba import tts
        gender = tts.effective_gender(self.user.get("gender"), None)
        out_dir = self._artifact_dir()
        tmp = out_dir / f"tmp-{uuid.uuid4().hex}.mp3"
        self.progress(f"Narrating {len(text):,} characters")
        try:
            result = tts.synthesize(text, lang, gender, str(tmp))
            artifact = self._write_artifact("audio", title, "narration.mp3", "audio/mpeg", source_path=tmp,
                                            meta={"lang": lang, "gender": gender, "voice": result.get("voice"), "chars": len(text)})
        except Exception as exc:
            raise ToolError(f"audio generation failed: {exc}") from exc
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        return {"artifact": artifact}

    def _collection_sections(self, lang: Optional[str] = None, max_pages_per_book: int = 8) -> List[Dict[str, Any]]:
        sections: List[Dict[str, Any]] = []
        for item in self.store.list_items(self.session_id, self.user_id):
            if lang and item.get("lang") and item.get("lang") != lang:
                continue
            heading = str(item.get("title") or "Untitled")
            if item.get("author"):
                heading += f" — {item.get('author')}"
            if item.get("kind") == "book" and item.get("book_id"):
                start = int(item.get("page_start") or 1)
                end = int(item.get("page_end") or start)
                pages = self._clean_pages(item["lang"], item["book_id"], start, end, max_pages=max_pages_per_book)
                text = "\n\n".join(f"[Page {p['page']}]\n{p['text']}" for p in pages if p.get("text"))
                if item.get("note"):
                    text = f"Note: {item['note']}\n\n" + text
                sections.append({"heading": heading, "text": text, "item": item,
                                 "lang": item["lang"], "book_id": item["book_id"],
                                 "pages": list(range(start, min(end, start + max_pages_per_book - 1) + 1)),
                                 "images": []})
            else:
                text = str(item.get("text") or "").strip()
                if item.get("note"):
                    text = (text + "\n\n" if text else "") + f"Note: {item['note']}"
                sections.append({"heading": heading, "text": text, "item": item, "lang": item.get("lang") or "en", "images": []})
        return sections

    def tool_generate_epub(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from maktaba.ebook import build_epub
        sections = self._collection_sections(args.get("lang"))
        if not sections:
            raise ToolError("collection is empty")
        lang = self._require_lang(args.get("lang"), self.session.get("language") or "ur")
        title = str(args.get("title") or self.session.get("title") or "Al-Maktaba Collection")
        pages: List[Tuple[int, str]] = []
        page_no = 1
        for section in sections:
            body = f"{section['heading']}\n\n{section['text'] or ''}".strip()
            if body:
                pages.append((page_no, body))
                page_no += 1
        if not pages:
            raise ToolError("collection has no text to publish")
        data = build_epub(title, "Curated with Al-Maktaba", lang, pages, identifier=f"maktaba:{self.session_id}")
        artifact = self._write_artifact("epub", title, "collection.epub", "application/epub+zip", data=data)
        return {"artifact": artifact}

    def _page_images_for_sections(self, sections: List[Dict[str, Any]], max_images: int = 12) -> List[Path]:
        paths: List[Path] = []
        from maktaba.page_render import ensure_page_image
        for section in sections:
            if not section.get("book_id") or not section.get("pages"):
                continue
            item = section["item"]
            lang = section["lang"]
            try:
                book = self.library.get_book(lang, section["book_id"]) or {}
                for p in section["pages"]:
                    if len(paths) >= max_images:
                        return paths
                    self.progress(f"Preparing page image {len(paths) + 1}")
                    rendered = ensure_page_image(lang, section["book_id"], int(p), book)
                    if rendered and Path(rendered).is_file():
                        paths.append(Path(rendered))
            except Exception:
                continue
        return paths

    def tool_generate_pdf(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from maktaba import artifacts as artifactgen
        sections = self._collection_sections(args.get("lang"), max_pages_per_book=10)
        if not sections:
            raise ToolError("collection is empty")
        paths = self._page_images_for_sections(sections, max_images=20)
        pdf_sections: List[Dict[str, Any]] = []
        image_iter = iter(paths)
        for section in sections:
            heading = section["heading"]
            body = section.get("text") or ""
            if section.get("book_id") and section.get("pages"):
                count = len(section["pages"])
                imgs = []
                for _ in range(count):
                    try:
                        imgs.append(next(image_iter))
                    except StopIteration:
                        break
                if imgs:
                    pdf_sections.append({"heading": heading, "text": body[:400] if body else "", "images": imgs})
                    continue
            if body:
                pdf_sections.append({"heading": heading, "text": body, "images": []})
        if not pdf_sections:
            raise ToolError("collection has no readable content")
        lang = self._require_lang(args.get("lang"), self.session.get("language") or "ur")
        title = str(args.get("title") or self.session.get("title") or "Al-Maktaba Collection")
        out_dir = self._artifact_dir()
        tmp = out_dir / f"tmp-{uuid.uuid4().hex}.pdf"
        try:
            artifactgen.build_pdf(tmp, title=title, author="Curated with Al-Maktaba", lang=lang, sections=pdf_sections)
            artifact = self._write_artifact("pdf", title, "collection.pdf", "application/pdf", source_path=tmp,
                                            meta={"pages": len(pdf_sections), "images": len(paths)})
        except Exception as exc:
            raise ToolError(f"PDF generation failed: {exc}") from exc
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        return {"artifact": artifact}

    def tool_generate_video(self, args: Dict[str, Any]) -> Dict[str, Any]:
        from maktaba import artifacts as artifactgen
        sections = self._collection_sections(args.get("lang"), max_pages_per_book=2)
        if not sections:
            raise ToolError("collection is empty")
        max_pages = max(1, min(int(args.get("max_pages") or 3), 10))
        images = self._page_images_for_sections(sections, max_images=max_pages)
        cover: Optional[Path] = None
        if not images:
            # Fallback cover image using Pillow so note-only collections can also produce video.
            try:
                from PIL import Image, ImageDraw
                out_dir = self._artifact_dir()
                cover = out_dir / f"cover-{uuid.uuid4().hex}.jpg"
                img = Image.new("RGB", (1280, 720), (24, 28, 38))
                draw = ImageDraw.Draw(img)
                title_text = str(args.get("title") or self.session.get("title") or "Al-Maktaba Collection")[:80]
                draw.text((80, 300), title_text, fill=(245, 238, 220))
                img.save(cover, quality=88)
                images = [cover]
            except Exception as exc:
                raise ToolError(f"could not create cover image: {exc}") from exc
        # Build narration audio first.
        audio_path: Optional[Path] = None
        try:
            audio_res = self.tool_generate_audio({"title": args.get("title") or "Collection narration",
                                                   "lang": args.get("lang") or self.session.get("language") or "ur"})
            audio_art = audio_res["artifact"]
            audio_path = Path(audio_art["file_path"])
        except Exception:
            audio_path = None
        out_dir = self._artifact_dir()
        tmp = out_dir / f"tmp-{uuid.uuid4().hex}.mp4"
        self.progress(f"Encoding video from {len(images)} images")
        try:
            artifactgen.build_video(tmp, images=images, audio_path=audio_path,
                                    title=str(args.get("title") or self.session.get("title") or "Collection"))
            artifact = self._write_artifact("video", str(args.get("title") or self.session.get("title") or "Collection video"),
                                            "video.mp4", "video/mp4", source_path=tmp,
                                            meta={"images": len(images), "has_audio": bool(audio_path)})
        except Exception as exc:
            raise ToolError(f"video generation failed: {exc}") from exc
        finally:
            tmp.unlink(missing_ok=True)
            if cover:
                cover.unlink(missing_ok=True)
        return {"artifact": artifact}

    def tool_publish_collection(self, args: Dict[str, Any]) -> Dict[str, Any]:
        public = args.get("public", True)
        if not isinstance(public, bool):
            raise ToolError("public must be true or false")
        if public and self.confirm_sharing and not self.session.get("is_public"):
            return {"public": False, "awaiting_user": True,
                    "note": "The user now sees a button under your reply that creates the link. It is not shared yet."}
        session = self.store.set_session_public(self.session_id, self.user_id, public)
        if session is None:
            raise ToolError("session not found")
        out: Dict[str, Any] = {"session": session, "public": public}
        if session.get("share_slug"):
            out["public_url"] = "/share/" + session["share_slug"]
        return out


def _without_private_fields(value: Any) -> Any:
    """Drop server paths and owner ids before results reach the model or remote agents."""
    if isinstance(value, dict):
        return {k: _without_private_fields(v) for k, v in value.items() if k not in ("file_path", "user_id")}
    if isinstance(value, list):
        return [_without_private_fields(v) for v in value]
    return value


_LANG_NAMES = {"ur": "Urdu", "ar": "Arabic", "en": "English", "hi": "Hindi"}


def describe_call(name: str, args: Dict[str, Any]) -> str:
    """One line telling the reader what a tool call is doing."""
    query = str(args.get("query") or "").strip()
    lang = _LANG_NAMES.get(str(args.get("lang") or ""), "")
    pages = f" {args['page_start']}" + (f"–{args['page_end']}" if args.get("page_end") else "") if args.get("page_start") else ""
    labels = {
        "search_catalog": f"Searching {lang + ' ' if lang else ''}books" + (f" for “{query}”" if query else "")
        + (f" from {args['source']}" if args.get("source") else ""),
        "search_library": f"Searching inside {lang + ' ' if lang else ''}books for “{query}”",
        "search_in_book": f"Looking for “{query}” in this book",
        "get_book": "Checking a book's details",
        "read_pages": f"Reading page{'s' if args.get('page_end') else ''}{pages}" if pages else "Reading the opening page",
        "add_book": "Adding a book to the collection",
        "add_excerpt": f"Saving an excerpt from page{pages or ' 1'}",
        "add_note": "Adding a note",
        "update_item": "Updating an item",
        "remove_item": "Removing an item",
        "update_collection": "Updating the collection's title or description",
        "list_collection": "Reviewing the collection",
        "summarize_collection": "Summarizing the collection",
        "translate_text": f"Translating into {args.get('target_language') or 'English'}",
        "transliterate_text": "Transliterating into Latin script",
        "generate_audio": "Recording the narration",
        "generate_epub": "Building the EPUB",
        "generate_pdf": "Building the PDF",
        "generate_video": "Building the video",
        "publish_collection": "Setting up sharing" if args.get("public", True) else "Turning the share link off",
        "list_artifacts": "Listing generated files",
    }
    return labels.get(name, name.replace("_", " ").capitalize())


def describe_result(name: str, result: Dict[str, Any]) -> str:
    """Short outcome shown next to a finished step."""
    def plural(n: int, word: str) -> str:
        return f"{n} {word}" + ("" if n == 1 else "s")
    if result.get("awaiting_user"):
        return "Waiting for you to confirm"
    if name == "search_catalog":
        return f"{plural(int(result.get('total') or 0), 'match').replace('matchs', 'matches')}, {result.get('readable_found', 0)} readable here"
    if name == "search_library":
        return plural(len(result.get("results") or []), "book") + " with matching passages"
    if name == "search_in_book":
        return f"Found on {plural(int(result.get('total') or 0), 'page')}"
    if name == "read_pages":
        return str(result.get("title") or "")
    if name == "get_book":
        return f"{result.get('title')}" + (f" · {result['page_count']} pages" if result.get("page_count") else " · catalog entry only")
    if isinstance(result.get("item"), dict):
        return str(result["item"].get("title") or "")
    if isinstance(result.get("artifact"), dict):
        return str(result["artifact"].get("title") or "")
    if isinstance(result.get("session"), dict):
        return str(result["session"].get("title") or "")
    if "items" in result:
        return plural(len(result["items"]), "item")
    return ""
