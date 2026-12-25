"""Chat agent loop for curating per-user library collections.

Uses OpenRouter tool-calling when available, with a deterministic tool-driven
fallback for common curation instructions when the LLM is unavailable.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional

from maktaba import llm
from maktaba.accounts import AccountStore, SUPPORTED_LANGS
from maktaba.agent_tools import AgentToolbox, ToolError


SYSTEM_PROMPT = """You are Al-Maktaba's library curation assistant.

You help the user shape their personal collection (the right-hand artifact panel) by talking back and forth.
Use the provided tools to search the catalog/library, inspect or read pages, add books/excerpts/notes, remove unwanted items, translate, transliterate, summarize, generate EPUB/PDF/audio/video artifacts, and publish/share the collection publicly.

Rules:
- Always use tools for book lookup and collection changes; never invent book_ids, titles or page text.
- Prefer archived readable books (readable=true) over catalog-only records when adding books. If only catalog metadata exists, tell the user it is not available as an archived copy yet.
- Add focused, high-quality items; do not spam many books. When the user asks for a topic, pick 2-5 relevant readable works and explain why.
- For excerpts, choose specific page ranges and keep them meaningful.
- Respect the user's language (ur, ar, en, hi) and gender voice preference; audio tools enforce profile gender automatically.
- Keep replies concise, friendly and structured. Mention what changed in the collection.
- When an action succeeds, state the resulting item(s) or artifact(s). If a tool fails, explain briefly and suggest the next step.
- You can ask a clarifying question when the request is ambiguous.
"""

QUICK_REPLIES = [
    "Find readable books on purification of the heart",
    "Show my collection",
    "Summarize my collection",
    "Publish this collection and give me the share link",
]

STOPWORDS = {
    "the", "a", "an", "of", "in", "on", "about", "book", "books", "read", "open", "find", "search",
    "for", "me", "please", "from", "download", "pages", "page", "show", "give", "some", "what", "do",
    "you", "have", "is", "are", "to", "and", "or", "with", "this", "that", "can", "i", "my", "add",
    "collection", "library", "readable", "make", "build", "create", "on", "the", "into",
}


class AssistantService:
    def __init__(self, store: AccountStore, catalog: Any, library: Any, search: Any = None, *, base_url: str = "", artifacts_root: Optional[str] = None):
        self.store = store
        self.catalog = catalog
        self.library = library
        self.search = search
        self.base_url = (base_url or "").rstrip("/")
        self.artifacts_root = artifacts_root

    def toolbox(self, user: Dict[str, Any], session_id: str) -> AgentToolbox:
        return AgentToolbox(
            self.store, user, session_id, catalog=self.catalog, library=self.library,
            search=self.search, base_url=self.base_url, artifacts_root=self.artifacts_root,
        )

    # ---- public entrypoints ---------------------------------------------
    def handle_message(self, user: Dict[str, Any], session_id: str, message: str, *, language: Optional[str] = None) -> Dict[str, Any]:
        text = re.sub(r"\s+", " ", (message or "").strip())[:4000]
        if not text:
            raise ValueError("message is required")
        session = self.store.get_session(session_id, int(user["id"]))
        if session is None:
            raise ValueError("session not found")
        lang = (language or session.get("language") or user.get("language") or "ur").lower()
        if lang not in SUPPORTED_LANGS:
            lang = "ur"
        toolbox = self.toolbox(user, session_id)
        user_msg = self.store.add_message(session_id, int(user["id"]), "user", text)
        history = self.store.list_messages(session_id, int(user["id"]), limit=30)
        llm_messages: List[Dict[str, Any]] = [{"role": "system", "content": self._system_prompt(user, session, toolbox)}]
        for entry in history:
            if entry.get("role") in ("user", "assistant") and entry.get("content"):
                llm_messages.append({"role": entry["role"], "content": entry["content"]})

        tool_events: List[Dict[str, Any]] = []
        reply = ""
        used_llm = False
        try:
            reply = self._run_llm_loop(toolbox, llm_messages, tool_events)
            used_llm = True
        except Exception as exc:
            if not tool_events:
                reply = self._fallback_reply(toolbox, text, lang, tool_events)
            else:
                reply = "I completed the requested collection actions, but the final language-model response failed. Please review the updated collection on the right."
            tool_events.append({"tool": "_error", "ok": False, "message": f"LLM unavailable: {type(exc).__name__}"})
        if not reply.strip():
            reply = self._fallback_reply(toolbox, text, lang, tool_events)
        self.store.add_message(session_id, int(user["id"]), "assistant", reply, tool_events)
        session_payload = toolbox._session_payload()
        return {
            "reply": reply,
            "session": session_payload,
            "tool_events": tool_events,
            "quick_replies": QUICK_REPLIES,
            "model": "llm" if used_llm else "fallback",
        }

    def _system_prompt(self, user: Dict[str, Any], session: Dict[str, Any], toolbox: AgentToolbox) -> str:
        items = toolbox.store.list_items(toolbox.session_id, toolbox.user_id)
        listing = []
        for item in items[:30]:
            listing.append(f"- #{item['id']} [{item.get('kind')}] {item.get('title') or 'Untitled'} ({item.get('lang')})")
        collection_summary = "\n".join(listing) if listing else "(empty collection)"
        return (
            SYSTEM_PROMPT
            + f"\nUser: {user.get('name') or user.get('email')} | preferred language: {user.get('language') or 'ur'} | voice gender: {user.get('gender') or 'male'}\n"
            + f"Current session: {session.get('title')} | session language: {session.get('language')} | session id: {session.get('id')}\n"
            + f"Current collection items:\n{collection_summary}\n"
        )

    def _run_llm_loop(self, toolbox: AgentToolbox, messages: List[Dict[str, Any]], tool_events: List[Dict[str, Any]]) -> str:
        tools = toolbox.openai_tools()
        final_text = ""
        for _ in range(7):
            result = llm.chat_completion(messages, tools=tools, max_tokens=1400)
            content = (result.get("content") or "").strip()
            calls = result.get("tool_calls") or []
            if calls:
                assistant_msg: Dict[str, Any] = {"role": "assistant", "content": content or ""}
                assistant_msg["tool_calls"] = calls
                messages.append(assistant_msg)
                for call in calls:
                    call_id = call.get("id") or "call_" + str(len(tool_events))
                    fn = call.get("function") or {}
                    name = str(fn.get("name") or "")
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                        if not isinstance(args, dict):
                            raise ValueError("arguments must be a JSON object")
                    except Exception as exc:
                        args = {}
                        err = f"invalid tool arguments: {exc}"
                        tool_events.append({"tool": name, "ok": False, "error": err})
                        messages.append({"role": "tool", "tool_call_id": call_id, "name": name, "content": json.dumps({"error": err})})
                        continue
                    try:
                        out = toolbox.call_tool(name, args)
                        tool_events.append({"tool": name, "ok": True, "args": _compact_args(args), "result": _summarize_result(out)})
                        messages.append({"role": "tool", "tool_call_id": call_id, "name": name, "content": json.dumps(out, ensure_ascii=False)[:10000]})
                    except Exception as exc:
                        err = str(exc) or type(exc).__name__
                        tool_events.append({"tool": name, "ok": False, "args": _compact_args(args), "error": err[:300]})
                        messages.append({"role": "tool", "tool_call_id": call_id, "name": name, "content": json.dumps({"error": err})})
                continue
            final_text = content
            break
        if not final_text:
            # Final model call without tools if the loop exhausted tool-call budget.
            last = llm.chat_completion(messages, tools=None, max_tokens=1000)
            final_text = (last.get("content") or "").strip()
        if not final_text:
            raise llm.LLMError("LLM returned empty final response")
        return final_text

    # ---- deterministic fallback -----------------------------------------
    def _fallback_reply(self, toolbox: AgentToolbox, text: str, lang: str, tool_events: List[Dict[str, Any]]) -> str:
        low = text.lower()
        def call(name: str, args: Dict[str, Any]) -> Any:
            try:
                out = toolbox.call_tool(name, args)
                tool_events.append({"tool": name, "ok": True, "args": _compact_args(args), "result": _summarize_result(out)})
                return out
            except Exception as exc:
                tool_events.append({"tool": name, "ok": False, "args": _compact_args(args), "error": str(exc)[:300]})
                raise

        try:
            if any(k in low for k in ("help", "what can you do", "how do you work")):
                return (
                    "I can build and curate your personal library collection. Ask me to:\n"
                    "• find readable books on a topic (e.g. “find books on purification of the heart”)\n"
                    "• add or remove books/excerpts/notes\n"
                    "• translate, transliterate or summarize texts\n"
                    "• generate EPUB, PDF, audio or video artifacts\n"
                    "• publish your collection and get a share link"
                )
            m = re.search(r"remove\s+(?:item\s+)?#?(\d+)", low)
            if m:
                call("remove_item", {"item_id": int(m.group(1))})
                return f"Removed item #{m.group(1)} from your collection."
            if any(k in low for k in ("share", "publish", "make public")):
                data = call("publish_collection", {"public": True})
                return f"Your collection is now public: {data.get('public_url')}"
            if "epub" in low:
                data = call("generate_epub", {})
                return f"Created EPUB: {data['artifact']['title']} ({data['artifact']['url']})"
            if "pdf" in low:
                data = call("generate_pdf", {})
                return f"Created PDF: {data['artifact']['title']} ({data['artifact']['url']})"
            if "video" in low:
                data = call("generate_video", {})
                return f"Created video: {data['artifact']['title']} ({data['artifact']['url']})"
            if any(k in low for k in ("audio", "narrate", "listen", "recite")):
                data = call("generate_audio", {"lang": lang})
                return f"Created audio narration: {data['artifact']['title']} ({data['artifact']['url']})"
            if "summar" in low:
                data = call("summarize_collection", {})
                return f"Summary saved: {data['artifact']['title']}\n\n{data['summary'][:1500]}"
            if "transliterat" in low:
                data = call("transliterate_text", {"lang": lang})
                return f"Transliteration saved: {data['artifact']['title']}\n\n{data['transliteration'][:1500]}"
            if "translat" in low:
                data = call("translate_text", {"lang": lang})
                return f"Translation saved: {data['artifact']['title']}\n\n{data['translation'][:1500]}"
            if any(k in low for k in ("show collection", "list collection", "what is in my collection", "my collection", "show items")):
                data = call("list_collection", {})
                items = data.get("items") or []
                if not items:
                    return "Your collection is empty. Ask me to find and add books on a topic to get started."
                lines = [f"Your collection has {len(items)} item(s):"]
                for item in items[:20]:
                    extra = f" (pages {item.get('page_start')}–{item.get('page_end') or item.get('page_start')})" if item.get("page_start") else ""
                    lines.append(f"• #{item['id']} [{item.get('kind')}] {item.get('title') or 'Untitled'}{extra}")
                return "\n".join(lines)
            if any(k in low for k in ("template", "fix", "css")):
                return "I'm the library assistant here; let's focus on curating and reading books. Try asking me to find books on a topic."
            # Search + add path
            query = re.sub(r"[?!.,،۔]", " ", text)
            for phrase in ("find", "search", "add", "build", "make", "create", "collection", "about", "on", "of", "readable", "book", "books", "please", "for me"):
                query = re.sub(r"\b" + re.escape(phrase) + r"\b", " ", query, flags=re.I)
            query = re.sub(r"\s+", " ", query).strip()
            if query:
                try:
                    lib = call("search_library", {"query": query, "lang": lang, "limit": 5})
                except Exception:
                    lib = {"results": []}
                results = lib.get("results") or []
                if results:
                    if any(k in low for k in ("add", "include", "put", "collect", "build")):
                        top = results[0]
                        data = call("add_book", {"lang": top.get("lang") or lang, "book_id": top.get("book_id"), "note": f"Suggested for: {query}"})
                        item = data.get("item") or {}
                        return f"Added “{item.get('title') or top.get('title')}” to your collection. I found {len(results)} matching book(s)."
                    lines = [f"I found {len(results)} readable match(es) for “{query}”:"]
                    for r in results:
                        lines.append(f"• {r.get('title') or r.get('book_id')} — {r.get('author') or 'Unknown'} ({r.get('lang')}/{r.get('book_id')})")
                    lines.append("Tell me which ones to add, or say “add the first one”.")
                    return "\n".join(lines)
            return (
                "I can help curate your collection. Try: “Find readable books on tawheed”, "
                "“Show my collection”, “Summarize my collection”, or “Publish this collection”."
            )
        except Exception as exc:
            return f"I couldn't complete that action: {exc}"


def _compact_args(args: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in (args or {}).items():
        if isinstance(value, str) and len(value) > 160:
            out[key] = value[:157] + "..."
        else:
            out[key] = value
    return out


def _summarize_result(result: Any) -> Any:
    if isinstance(result, dict):
        if "artifact" in result and isinstance(result["artifact"], dict):
            art = result["artifact"]
            return {"artifact": {"id": art.get("id"), "kind": art.get("kind"), "title": art.get("title"), "url": art.get("url")}}
        if "item" in result and isinstance(result["item"], dict):
            item = result["item"]
            return {"item": {"id": item.get("id"), "kind": item.get("kind"), "title": item.get("title"), "lang": item.get("lang")}}
        if "books" in result:
            return {"books": [{"lang": b.get("lang"), "book_id": b.get("book_id"), "title": b.get("title"), "readable": b.get("readable")} for b in result["books"][:5]]}
        if "results" in result:
            return {"results": [{"lang": r.get("lang"), "book_id": r.get("book_id"), "title": r.get("title")} for r in result["results"][:5]]}
        if "session" in result:
            s = result["session"]
            return {"session": {"id": s.get("id"), "title": s.get("title"), "public_url": result.get("public_url") or s.get("public_url")}}
        if "items" in result:
            return {"items": len(result.get("items") or []), "artifacts": len(result.get("artifacts") or [])}
        return {k: result[k] for k in list(result.keys())[:6] if not isinstance(result[k], (dict, list))}
    if isinstance(result, list):
        return {"count": len(result)}
    return result
