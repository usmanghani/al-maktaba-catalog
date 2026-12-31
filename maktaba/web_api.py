"""HTTP handlers for the chat-first assistant: auth, sessions, collections, artifacts, public sharing."""
from __future__ import annotations

import hmac
import json
import os
import queue
import re
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from maktaba import auth as google_auth, page_render, share_page
from maktaba.accounts import SUPPORTED_LANGS
from maktaba.agent import QuotaError, SessionBusyError
from maktaba.agent_tools import ToolError, TOOL_DEFS
from maktaba.documents import TranscriptionUnavailable

SESSION_COOKIE = "maktaba_session"
OAUTH_COOKIE = "maktaba_oauth"
ITEM_FIELDS = ("id", "kind", "lang", "book_id", "title", "author", "page_start", "page_end", "note", "text", "created_at")
ARTIFACT_FIELDS = ("id", "kind", "title", "mime", "filename", "size", "created_at")
NEW_ITEM_FIELDS = ("kind", "lang", "book_id", "title", "author", "page_start", "page_end", "note", "text")
PING_SECONDS = 10


def _daily_limit(name: str, default: int) -> int:
    return int(os.environ.get(name) or default)


class UserMCPExecutor:
    """MCP executor scoped to one authenticated user; agents choose a session."""

    def __init__(self, assistant: Any, store: Any, user: Dict[str, Any], base_url: str):
        self.assistant = assistant
        self.store = store
        self.user = user
        self.user_id = int(user["id"])
        self.base_url = base_url

    def list_tools(self) -> List[Dict[str, Any]]:
        session_prop = {
            "type": "string",
            "description": "Target collection/session id. Defaults to the user's most recent session.",
        }
        tools: List[Dict[str, Any]] = [
            {"name": "list_sessions", "description": "List this user's collections/sessions with ids, titles and counts.",
             "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
            {"name": "create_session", "description": "Create a new collection/session for this user and return its id.",
             "inputSchema": {"type": "object", "properties": {
                 "title": {"type": "string"}, "language": {"type": "string", "enum": list(SUPPORTED_LANGS)},
             }, "additionalProperties": False}},
        ]
        for tool in TOOL_DEFS:
            schema = json.loads(json.dumps(tool.get("inputSchema") or {"type": "object", "properties": {}}))
            props = schema.setdefault("properties", {})
            props["session_id"] = session_prop
            tools.append({"name": tool["name"], "description": tool["description"], "inputSchema": schema})
        return tools

    def _resolve_session(self, session_id: Optional[str]) -> str:
        if session_id:
            session = self.store.get_session(str(session_id), self.user_id)
            if session is None:
                raise ToolError("session not found or not owned by user")
            return str(session["id"])
        sessions = self.store.list_sessions(self.user_id)
        if sessions:
            return str(sessions[0]["id"])
        created = self.store.create_session(self.user_id, "MCP collection", self.user.get("language") or "ur", self.user.get("gender"))
        return str(created["id"])

    def call_tool(self, name: str, args: Dict[str, Any]) -> Any:
        args = dict(args or {})
        if name == "list_sessions":
            return {"sessions": self.store.list_sessions(self.user_id)}
        if name == "create_session":
            session = self.store.create_session(
                self.user_id, str(args.get("title") or "MCP collection"),
                str(args.get("language") or self.user.get("language") or "ur"), self.user.get("gender"),
            )
            session["messages"], session["items"], session["artifacts"] = [], [], []
            return {"session": session}
        session_id = args.pop("session_id", None)
        sid = self._resolve_session(session_id)
        return self.assistant.toolbox(self.user, sid, base_url=self.base_url).call_tool(name, args)


class UserA2AService:
    """A2A service adapter over the chat assistant, scoped to one bearer user."""

    def __init__(self, assistant: Any, store: Any, user: Dict[str, Any], base_url: str):
        self.assistant = assistant
        self.base_url = base_url
        self.store = store
        self.user = user
        self.user_id = int(user["id"])

    def handle_message(self, text: str, context: Dict[str, Any]) -> Dict[str, Any]:
        self.assistant.check_quota(self.user_id)
        sid = None
        for key in ("sessionId", "session_id", "contextId", "context_id"):
            candidate = context.get(key)
            if candidate and self.store.get_session(str(candidate), self.user_id) is not None:
                sid = str(candidate)
                break
        if sid is None:
            sessions = self.store.list_sessions(self.user_id)
            if sessions:
                sid = str(sessions[0]["id"])
            else:
                sid = str(self.store.create_session(self.user_id, "A2A collection", self.user.get("language") or "ur", self.user.get("gender"))["id"])
        result = self.assistant.handle_message(self.user, sid, text)
        artifacts = [{**{k: a.get(k) for k in ARTIFACT_FIELDS}, "url": self.base_url + a["url"]}
                     for a in self.store.list_artifacts(sid, self.user_id)]
        return {
            # Remote agents need absolute links.
            "reply": result["reply"].replace("](/", f"]({self.base_url}/"),
            "session_id": sid,
            "artifacts": artifacts,
            "tool_events": [{k: e[k] for k in ("tool", "label", "ok", "detail")} for e in result["tool_events"] if e["type"] == "tool"],
        }


class AssistantWebAPI:
    def __init__(self, handler: Any):
        self.h = handler
        self.store = handler.store
        self.assistant = handler.assistant
        self.documents = handler.documents

    # ---- views -----------------------------------------------------------
    def _session_view(self, session: Dict[str, Any], include_messages: bool = True) -> Dict[str, Any]:
        out = {k: v for k, v in session.items() if k not in ("user_id", "deleted_at")}
        out["public_url"] = f"/share/{session['share_slug']}" if session.get("is_public") else ""
        out["running"] = self.assistant.is_running(session["id"])
        user_id = int(session["user_id"])
        if include_messages:
            out["messages"] = [{k: m[k] for k in ("id", "role", "content", "tool_events", "created_at")}
                               for m in self.store.list_messages(session["id"], user_id)]
            fb_by_msg: Dict[int, Dict[str, Any]] = {}
            try:
                for fb in self.store.list_feedback(user_id, session_id=session["id"], limit=500):
                    if fb.get("assistant_message_id") is not None:
                        fb_by_msg[int(fb["assistant_message_id"])] = fb
            except Exception:
                fb_by_msg = {}
            for m in out["messages"]:
                if m["role"] == "assistant" and m["id"] in fb_by_msg:
                    m["feedback"] = self._feedback_view(fb_by_msg[m["id"]], full=False)
        out["items"] = [self._item_view(i) for i in self.store.list_items(session["id"], user_id)]
        out["artifacts"] = [self._artifact_view(a, "/api/artifacts") for a in self.store.list_artifacts(session["id"], user_id)]
        return out

    @staticmethod
    def _artifact_view(artifact: Dict[str, Any], prefix: str) -> Dict[str, Any]:
        return {**{k: artifact.get(k) for k in ARTIFACT_FIELDS}, "url": f"{prefix}/{artifact['id']}/content"}

    def _item_view(self, item: Dict[str, Any], slug: str = "") -> Dict[str, Any]:
        """Item plus where to read it; ``slug`` selects links that work without signing in."""
        view = {k: item.get(k) for k in ITEM_FIELDS}
        view.update(readable=False, read_url="", cover_url="", source_url="")
        lang, book_id = item["lang"], item.get("book_id")
        if not book_id:
            return view
        book = self.h.library.get_book(lang, book_id)
        source = (book or {}).get("source_page")
        if book:
            page = int(item.get("page_start") or 1)
            params = {"lang": lang, "id": book_id, "page": page}
            view["readable"] = True
            if slug:
                view["read_url"] = f"/share/{slug}/read/{item['id']}"
                view["cover_url"] = f"/api/public/sessions/{slug}/items/{item['id']}/image?page={page}&thumb=1"
            else:
                view["read_url"] = "/read?" + urlencode(params)
                view["cover_url"] = "/api/page-image?" + urlencode({**params, "thumb": 1})
        if not source:
            entry = self.h.catalog.get_book(lang, book_id) or {}
            source = entry.get("page") or entry.get("url")
        if source and urlsplit(str(source)).scheme in ("http", "https"):
            view["source_url"] = str(source)
        return view

    def _user_safe(self, user: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not user:
            return None
        return {k: user.get(k) for k in ("id", "email", "name", "picture", "language", "gender", "created_at", "last_login_at")}

    def _set_session_cookie(self, raw: str) -> str:
        proto = (self.h.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
        parts = [f"{SESSION_COOKIE}={raw}", "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=2592000"]
        if proto == "https":
            parts.append("Secure")
        return "; ".join(parts)

    def _clear_session_cookie(self) -> str:
        return f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"

    def _redirect(self, location: str, cookies: Tuple[str, ...] = ()) -> None:
        self.h.send_response(302)
        self.h.send_header("Location", location)
        for cookie in cookies:
            self.h.send_header("Set-Cookie", cookie)
        self.h.send_header("Cache-Control", "no-store")
        self.h.send_header("Content-Length", "0")
        self.h.end_headers()

    def _require_user(self) -> Optional[Dict[str, Any]]:
        user = self.h._current_user()
        if user is None:
            self.h._error(401, "authentication required")
            return None
        return user

    def _require_account_owner(self) -> Optional[Dict[str, Any]]:
        """Signed-in person, not an API token: a leaked token must not mint or revoke tokens."""
        if self.h._bearer_token():
            self.h._error(403, "sign in with a browser to manage API tokens")
            return None
        return self._require_user()

    def _limited(self, key: str, limit: int, window: float, message: str) -> bool:
        if self.h.server.limiter.allow(key, limit, window):
            return False
        self.h._error(429, message)
        return True

    # ---- login/auth endpoints -------------------------------------------
    def handle_google_login(self, query: Dict[str, list]) -> bool:
        next_path = google_auth.sanitize_next((query.get("next") or ["/"])[0])
        if not google_auth.google_configured():
            self._redirect("/?auth_error=not_configured")
            return True
        # Google returns to the public address; start there so the browser that
        # begins the login holds the cookie that must finish it.
        public = google_auth.public_base_url(self.h._base_url())
        if urlsplit(public).netloc.lower() != (self.h.headers.get("Host") or "").lower():
            self._redirect(f"{public}/auth/google/login?" + urlencode({"next": next_path}))
            return True
        if self._limited(f"oauth:{self.h.client_key()}", 30, 300, "too many login attempts; try again later"):
            return True
        info = google_auth.start_login(self.h._base_url())
        self.store.create_oauth_state(info["state"], info["nonce"], info["code_verifier"], info["redirect_uri"], next_path)
        secure = "; Secure" if public.startswith("https:") else ""
        self._redirect(info["url"], (f"{OAUTH_COOKIE}={info['state']}; Path=/auth; HttpOnly; SameSite=Lax; Max-Age=900{secure}",))
        return True

    def handle_google_callback(self, query: Dict[str, list]) -> bool:
        clear = f"{OAUTH_COOKIE}=; Path=/auth; HttpOnly; SameSite=Lax; Max-Age=0"
        if query.get("error"):
            self._redirect("/?auth_error=denied", (clear,))
            return True
        state = (query.get("state") or [""])[0]
        # The state must belong to this browser, or a stranger's login could be planted here.
        bound = hmac.compare_digest(state.encode(), self.h._cookies().get(OAUTH_COOKIE, "").encode())
        record = self.store.consume_oauth_state(state) if state and bound else None
        if record is None:
            self._redirect("/?auth_error=expired", (clear,))
            return True
        try:
            profile = google_auth.finish_login(
                (query.get("code") or [""])[0], record["code_verifier"], record["redirect_uri"], record["nonce"])
        except google_auth.AuthError as exc:
            print(f"[auth] Google login failed: {exc}", flush=True)
            self._redirect("/?auth_error=failed", (clear,))
            return True
        user = self.store.upsert_google_user(
            profile["google_sub"], profile["email"], profile["name"], profile["picture"], profile["locale"])
        raw_session = self.store.create_auth_session(int(user["id"]))
        self._redirect(google_auth.sanitize_next(record.get("next_path")), (self._set_session_cookie(raw_session), clear))
        return True

    # ---- GET -------------------------------------------------------------
    def handle_get(self, path: str, query: Dict[str, list]) -> bool:
        if path == "/auth/google/login":
            return self.handle_google_login(query)
        if path == "/auth/google/callback":
            return self.handle_google_callback(query)
        if path == "/api/auth/me":
            return self._handle_auth_me()
        if path == "/api/me":
            return self._handle_get_me()
        if path == "/api/tokens":
            user = self._require_account_owner()
            if not user:
                return True
            self.h._json({"tokens": self.store.list_api_tokens(int(user["id"]))})
            return True
        if path == "/api/feedback":
            user = self._require_user()
            if not user:
                return True
            is_admin = self.store.is_admin_user(user)
            rows = self.store.list_feedback(
                int(user["id"]),
                status=(query.get("status") or [""])[0] or None,
                rating=(query.get("rating") or [""])[0] or None,
                session_id=(query.get("session_id") or [""])[0] or None,
                include_all=bool(is_admin and (query.get("all") or [""])[0] == "1"),
                limit=500,
            )
            self.h._json({"feedback": [self._feedback_view(f, full=True) for f in rows], "is_admin": is_admin})
            return True
        if path == "/api/feedback/export":
            user = self._require_user()
            if not user:
                return True
            is_admin = self.store.is_admin_user(user)
            rows = self.store.list_feedback(
                int(user["id"]),
                status=(query.get("status") or [""])[0] or None,
                include_all=bool(is_admin and (query.get("all") or [""])[0] == "1"),
                limit=1000,
            )
            examples = [self._feedback_view(f, full=True) for f in rows if (f.get("suggested_answer") or "").strip()]
            fmt = (query.get("format") or ["jsonl"])[0]
            if fmt == "json":
                payload = json.dumps({"count": len(examples), "examples": examples}, ensure_ascii=False, indent=2).encode("utf-8")
                self.h._send(200, payload, "application/json; charset=utf-8",
                             extra={"Content-Disposition": 'attachment; filename="maktaba-feedback.json"'})
                return True
            lines = []
            for ex in examples:
                item = {
                    "messages": [
                        {"role": "user", "content": ex["question"]},
                        {"role": "assistant", "content": ex["suggested_answer"]},
                    ],
                    "metadata": {
                        "feedback_id": ex["id"], "rating": ex["rating"], "status": ex["status"],
                        "comment": ex["comment"], "session_id": ex["session_id"], "model": ex["model"],
                    },
                }
                lines.append(json.dumps(item, ensure_ascii=False))
            body = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
            self.h._send(200, body, "application/jsonl; charset=utf-8",
                         extra={"Content-Disposition": 'attachment; filename="maktaba-feedback.jsonl"'})
            return True
        if path == "/api/sessions":
            user = self._require_user()
            if not user:
                return True
            self.h._json({"sessions": self.store.list_sessions(int(user["id"]))})
            return True
        m = re.fullmatch(r"/api/sessions/([^/]+)", path)
        if m:
            user = self._require_user()
            if not user:
                return True
            session = self.store.get_session(m.group(1), int(user["id"]))
            if session is None:
                self.h._error(404, "session not found")
                return True
            self.h._json({"session": self._session_view(session)})
            return True
        m = re.fullmatch(r"/api/artifacts/([^/]+)/content", path)
        if m:
            return self._handle_artifact_content(m.group(1))
        m = re.fullmatch(r"/api/public/sessions/([\w-]+)/items/(\d+)/(info|page|image|search)", path)
        if m:
            return self._handle_public_reader(m.group(1), int(m.group(2)), m.group(3), query)
        m = re.fullmatch(r"/api/public/sessions/([\w-]+)", path)
        if m:
            if self._public_limited("collection"):
                return True
            session = self._public_session(m.group(1))
            if session:
                self.h._json({"session": session})
            return True
        m = re.fullmatch(r"/api/public/sessions/([\w-]+)/artifacts/([^/]+)/content", path)
        if m:
            return self._handle_artifact_content(m.group(2), m.group(1))
        m = re.fullmatch(r"/share/([\w-]+)(?:/read/(\d+))?/?", path)
        if m:
            return self._handle_share_page(m.group(1), m.group(2))
        if path in _READER_ROUTES:
            return self._handle_reader(_READER_ROUTES[path], query)
        if path == "/.well-known/agent-card.json":
            return self._handle_agent_card()
        return False

    def _handle_auth_me(self) -> bool:
        user = self.h._current_user()
        self.h._json({
            "authenticated": bool(user),
            "google_configured": google_auth.google_configured(),
            "dev_login": google_auth.dev_login_enabled(),
            "admin_login": bool(os.environ.get("MAKTABA_AUTH_PASSWORD")),
            "user": self._user_safe(user),
        })
        return True

    def _handle_get_me(self) -> bool:
        user = self._require_user()
        if not user:
            return True
        self.h._json({"user": self._user_safe(user)})
        return True

    # ---- POST ------------------------------------------------------------
    def handle_post(self, path: str, query: Dict[str, list]) -> bool:
        if path == "/auth/logout":
            cookie = self.h._cookies().get(SESSION_COOKIE, "")
            if cookie:
                self.store.delete_auth_session(cookie)
            self.h._json({"ok": True}, extra={"Set-Cookie": self._clear_session_cookie()})
            return True
        if path == "/api/auth/dev-login":
            return self._handle_dev_login()
        if path == "/api/auth/basic-login":
            return self._handle_basic_login()
        if path == "/a2a":
            return self._handle_a2a_post()
        if path == "/mcp" and self.h._bearer_token():
            return self._handle_mcp_post_user()
        if path == "/api/reader/transcribe":
            return self._handle_transcribe()
        m = re.fullmatch(r"/api/shared/([\w-]+)/copy", path)
        if m:
            return self._handle_copy_shared(m.group(1))
        if path == "/api/feedback":
            user = self._require_user()
            if not user:
                return True
            return self._handle_feedback_post(user)
        m_fb = re.fullmatch(r"/api/feedback/([0-9a-f]{12,32})/(update|delete)", path)
        if m_fb:
            user = self._require_user()
            if not user:
                return True
            if m_fb.group(2) == "delete":
                return self._feedback_delete(user, m_fb.group(1))
            body = self.h._read_json(256 * 1024) or {}
            if not isinstance(body, dict):
                raise ValueError("JSON object required")
            return self._feedback_patch(user, m_fb.group(1), body)
        if path == "/api/tokens":
            user = self._require_account_owner()
            if not user:
                return True
            if self._limited(f"token:{user['id']}", 10, 60, "too many tokens created; wait a minute"):
                return True
            body = self.h._read_json(32 * 1024) or {}
            if not isinstance(body, dict):
                raise ValueError("JSON object required")
            label = str(body.get("label") or "API token")[:80]
            token = self.store.create_api_token(int(user["id"]), label)
            self.h._json({"token": token["token"], "token_info": {k: token[k] for k in ("id", "prefix", "label", "created_at", "last_used_at", "revoked_at")}})
            return True
        if path == "/api/sessions":
            user = self._require_user()
            if not user:
                return True
            body = self.h._read_json(64 * 1024) or {}
            if not isinstance(body, dict):
                raise ValueError("JSON object required")
            session = self.store.create_session(
                int(user["id"]), str(body.get("title") or ""),
                str(body.get("language") or user.get("language") or "ur"),
                body.get("gender") or user.get("gender"),
            )
            self.h._json({"session": self._session_view(session)}, status=201)
            return True
        m = re.fullmatch(r"/api/sessions/([^/]+)/messages", path)
        if m:
            user = self._require_user()
            if not user:
                return True
            body = self.h._read_json(256 * 1024)
            if not isinstance(body, dict):
                raise ValueError("JSON object required")
            message = str(body.get("message") or "").strip()
            if not message:
                raise ValueError("message is required")
            if len(message) > 4000:
                raise ValueError("message must be at most 4000 characters")
            return self._handle_message(user, m.group(1), message)
        m = re.fullmatch(r"/api/sessions/([^/]+)/cancel", path)
        if m:
            user = self._require_user()
            if not user:
                return True
            if self.store.get_session(m.group(1), int(user["id"])) is None:
                self.h._error(404, "session not found")
                return True
            self.h._json({"cancelled": self.assistant.cancel(m.group(1))})
            return True
        m = re.fullmatch(r"/api/sessions/([^/]+)/items", path)
        if m:
            user = self._require_user()
            if not user:
                return True
            body = self.h._read_json(256 * 1024)
            if not isinstance(body, dict):
                raise ValueError("JSON object required")
            item = self.store.add_item(m.group(1), int(user["id"]), **{k: body[k] for k in NEW_ITEM_FIELDS if k in body})
            if item is None:
                self.h._error(404, "session not found")
                return True
            session = self.store.get_session(m.group(1), int(user["id"]))
            self.h._json({"item": item, "session": self._session_view(session) if session else {}})
            return True
        return False

    # ---- chat ------------------------------------------------------------
    def _handle_message(self, user: Dict[str, Any], session_id: str, message: str) -> bool:
        user_id = int(user["id"])
        if self.store.get_session(session_id, user_id) is None:
            self.h._error(404, "session not found")
            return True
        if self.assistant.is_running(session_id):
            self.h._error(409, "The assistant is still working on your previous message.")
            return True
        try:
            self.assistant.check_quota(user_id)
        except QuotaError as exc:
            self.h._error(429, str(exc))
            return True
        if "text/event-stream" in (self.h.headers.get("Accept") or ""):
            self._stream_message(user, session_id, message)
            return True
        try:
            result = self.assistant.handle_message(user, session_id, message)
        except SessionBusyError as exc:
            self.h._error(409, str(exc))
            return True
        self.h._json({**result, "session": self._session_view(self.store.get_session(session_id, user_id))})
        return True

    def _stream_message(self, user: Dict[str, Any], session_id: str, message: str) -> None:
        """Relay agent events as server-sent events.

        The agent runs in its own thread: if the reader's connection drops, the
        turn still finishes and is saved.
        """
        user_id = int(user["id"])
        events: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue()

        def work() -> None:
            try:
                self.assistant.handle_message(user, session_id, message, emit=events.put)
                events.put({"type": "done"})
            except (SessionBusyError, ValueError) as exc:
                events.put({"type": "error", "message": str(exc)})
            except Exception as exc:
                print(f"[agent] turn failed for {session_id}: {type(exc).__name__}: {exc}", flush=True)
                events.put({"type": "error", "message": "Something went wrong on our side. Please try again."})
            finally:
                events.put(None)

        threading.Thread(target=work, daemon=True, name=f"agent-{session_id[-6:]}").start()
        self.h.start_event_stream()
        while True:
            try:
                event = events.get(timeout=PING_SECONDS)
            except queue.Empty:
                self.h.wfile.write(b": ping\n\n")
                self.h.wfile.flush()
                continue
            if event is None:
                return
            if event["type"] in ("collection", "done"):
                session = self.store.get_session(session_id, user_id)
                if session is None:  # Deleted from another tab while the agent was working.
                    return
                event = {**event, "session": self._session_view(session)}
            self.h.wfile.write(f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8"))
            self.h.wfile.flush()

    # ---- reader ----------------------------------------------------------
    def _handle_reader(self, action: str, query: Dict[str, list]) -> bool:
        lang = self.h._param(query, "lang", "ur") or "ur"
        book_id = self.h._param(query, "id")
        if not book_id:
            raise ValueError("missing required parameter: id")
        return self._read(action, lang, book_id, query, 1, None)

    def _handle_public_reader(self, slug: str, item_id: int, action: str, query: Dict[str, list]) -> bool:
        """Read a shared item without signing in, limited to the pages that were shared."""
        if self._public_limited(action):
            return True
        session = self.store.get_public_session(slug)
        item = self.store.get_item(session["id"], int(session["user_id"]), item_id) if session else None
        if item is None or not item.get("book_id"):
            self.h._error(404, "This shared item is no longer available.")
            return True
        first = int(item.get("page_start") or 1)
        last = int(item.get("page_end") or first) if item.get("page_start") else None
        return self._read(action, item["lang"], item["book_id"], query, first, last)

    def _public_limited(self, action: str) -> bool:
        limit = {"image": 300, "search": 20, "collection": 60}.get(action, 120)
        return self._limited(f"public-{action}:{self.h.client_key()}", limit, 60, "Too many requests. Wait a moment and try again.")

    def _read(self, action: str, lang: str, book_id: str, query: Dict[str, list], first: int, last: Optional[int]) -> bool:
        if action == "search":
            result = self.documents.search(lang, book_id, (self.h._param(query, "q") or "")[:200], first=first, last=last)
        elif action == "info":
            result = self.documents.info(lang, book_id)
            if result:
                result["first_page"] = min(first, max(1, result["page_count"]))
                result["last_page"] = min(last or result["page_count"], result["page_count"])
                try:
                    from maktaba import searchable as searchable_pdf
                    result["searchable_pdf"] = searchable_pdf.is_available(lang, book_id)
                except Exception:
                    result["searchable_pdf"] = False
        else:
            try:
                page = int(self.h._param(query, "page") or first)
            except ValueError:
                raise ValueError("page must be an integer")
            if page < first or (last is not None and page > last):
                self.h._error(403, "This page is outside the shared passage.")
                return True
            if action == "image":
                return self._send_page_image(lang, book_id, page, bool(self.h._param(query, "thumb")))
            result = self.documents.page(lang, book_id, page)
        if result is None:
            self.h._error(404, "book is not available for online reading")
            return True
        self.h._json(result)
        return True

    def _send_page_image(self, lang: str, book_id: str, page: int, thumb: bool) -> bool:
        book = self.h.library.get_book(lang, book_id)
        if book is None or page < 1:
            self.h._error(404, "book is not available for online reading")
            return True
        render = page_render.ensure_thumbnail if thumb else page_render.ensure_page_image
        image = render(lang, book_id, page, book)
        if image is None:
            self.h._error(404, "page image not available for this book")
            return True
        self.h._send(200, image.read_bytes(), "image/jpeg", extra={"Cache-Control": "private, max-age=86400"})
        return True

    def _handle_transcribe(self) -> bool:
        user = self._require_user()
        if not user:
            return True
        if self._limited(f"transcribe:{user['id']}", 30, 3600, "You've transcribed many pages this hour. Try again later."):
            return True
        body = self.h._read_json(8 * 1024)
        if not isinstance(body, dict):
            raise ValueError("JSON object required")
        try:
            result = self.documents.transcribe(
                str(body.get("lang") or ""), str(body.get("id") or ""), int(body.get("page") or 0),
                int(user["id"]), _daily_limit("MAKTABA_TRANSCRIBE_DAILY_LIMIT", 500))
        except TranscriptionUnavailable as exc:
            self.h._error(503, str(exc))
            return True
        if result is None:
            self.h._error(404, "book is not available for online reading")
            return True
        self.h._json(result)
        return True

    def _handle_copy_shared(self, slug: str) -> bool:
        user = self._require_user()
        if not user:
            return True
        if self._limited(f"copy:{user['id']}", 20, 3600, "Too many copies in an hour. Try again later."):
            return True
        session = self.store.get_public_session(slug)
        if session is None:
            self.h._error(404, "This collection is no longer shared.")
            return True
        copy = self.store.copy_session(session["id"], int(user["id"]))
        self.h._json({"session": self._session_view(copy)}, status=201)
        return True

    def _bearer_user(self) -> Optional[Dict[str, Any]]:
        token = self.h._bearer_token()
        if not token:
            return None
        return self.store.get_user_by_api_token(token)

    def _handle_mcp_post_user(self) -> bool:
        user = self._bearer_user()
        if user is None:
            self.h._error(401, "invalid or missing bearer token")
            return True
        try:
            payload = self.h._read_json(max_bytes=2 * 1024 * 1024)
        except ValueError as exc:
            self.h._json({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}, status=400)
            return True
        from maktaba.protocols import handle_mcp
        executor = UserMCPExecutor(self.assistant, self.store, user, self.h._base_url())
        protocol_version = self.h.headers.get("MCP-Protocol-Version")
        result = handle_mcp(payload, executor=executor, protocol_version=protocol_version, user=user)
        if result is None:
            self.h._send(202, b"", "application/json; charset=utf-8")
            return True
        self.h._json(result)
        return True

    def _handle_a2a_post(self) -> bool:
        user = self._bearer_user()
        if user is None:
            self.h._error(401, "invalid or missing bearer token")
            return True
        header_version = (self.h.headers.get("A2A-Version") or "").strip() or None
        try:
            payload = self.h._read_json(max_bytes=2 * 1024 * 1024)
        except ValueError as exc:
            self.h._json({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}, status=400)
            return True
        from maktaba.protocols import handle_a2a
        service = UserA2AService(self.assistant, self.store, user, self.h._base_url())
        result = handle_a2a(payload, service=service, task_store=self.store, user=user, base_url=self.h._base_url(), a2a_version=header_version)
        if result is None:
            self.h._send(202, b"", "application/json; charset=utf-8", extra={"A2A-Version": "1.0"})
            return True
        self.h._json(result, extra={"A2A-Version": "1.0"})
        return True

    def _handle_basic_login(self) -> bool:
        limiter = self.h.server.limiter
        if limiter.blocked("admin-login-failures", 200, 3600):
            self.h._error(429, "too many login attempts; try again later")
            return True
        if self._limited(f"basic-login:{self.h.client_key()}", 10, 300, "too many login attempts; try again later"):
            return True
        expected_user = os.environ.get("MAKTABA_AUTH_USER", "maktaba")
        expected_pass = os.environ.get("MAKTABA_AUTH_PASSWORD", "")
        if not expected_pass:
            self.h._error(404, "admin login is disabled")
            return True
        body = self.h._read_json(32 * 1024) or {}
        if not isinstance(body, dict):
            raise ValueError("JSON object required")
        username = str(body.get("username") or "")
        password = str(body.get("password") or "")
        # compare_digest rejects non-ASCII str, so compare bytes.
        if not (hmac.compare_digest(username.encode(), expected_user.encode())
                and hmac.compare_digest(password.encode(), expected_pass.encode())):
            limiter.allow("admin-login-failures", 200, 3600)
            self.h._error(401, "invalid username or password")
            return True
        user = self.h._ensure_local_admin_user()
        raw_session = self.store.create_auth_session(int(user["id"]))
        self.h._json({"user": self._user_safe(user)}, extra={"Set-Cookie": self._set_session_cookie(raw_session)})
        return True

    def _handle_dev_login(self) -> bool:
        if not google_auth.dev_login_enabled():
            self.h._error(404, "dev login is disabled")
            return True
        if self._limited(f"dev-login:{self.h.client_key()}", 20, 300, "too many login attempts; try again later"):
            return True
        body = self.h._read_json(32 * 1024) or {}
        if not isinstance(body, dict):
            raise ValueError("JSON object required")
        email = str(body.get("email") or "dev@localhost").strip().lower()
        if "@" not in email:
            email = email + "@localhost"
        name = str(body.get("name") or email.split("@")[0])[:120]
        user = self.store.upsert_google_user("dev:" + email, email, name, "", "")
        raw_session = self.store.create_auth_session(int(user["id"]))
        self.h._json({"user": self._user_safe(user)}, extra={"Set-Cookie": self._set_session_cookie(raw_session)})
        return True

    # ---- PATCH / DELETE --------------------------------------------------
    def handle_patch(self, path: str) -> bool:
        user = self._require_user()
        if not user:
            return True
        body = self.h._read_json(256 * 1024)
        if not isinstance(body, dict):
            raise ValueError("JSON object required")
        if path == "/api/me":
            fields = {k: body[k] for k in ("name", "language", "gender") if k in body and body[k] is not None}
            self.h._json({"user": self._user_safe(self.store.update_user(int(user["id"]), **fields))})
            return True
        m = re.fullmatch(r"/api/feedback/([0-9a-f]{12,32})", path)
        if m:
            return self._feedback_patch(user, m.group(1), body)
        m = re.fullmatch(r"/api/sessions/([^/]+)", path)
        if m:
            session_id = m.group(1)
            fields = {k: body[k] for k in ("title", "summary", "language", "gender") if body.get(k) is not None}
            session = self.store.update_session(session_id, int(user["id"]), **fields)
            if session is not None and "is_public" in body:
                if not isinstance(body["is_public"], bool):
                    raise ValueError("is_public must be true or false")
                session = self.store.set_session_public(session_id, int(user["id"]), body["is_public"])
            if session is None:
                self.h._error(404, "session not found")
                return True
            self.h._json({"session": self._session_view(session)})
            return True
        m = re.fullmatch(r"/api/sessions/([^/]+)/items/(\d+)", path)
        if m:
            fields = {k: body[k] for k in ("note", "title") if k in body and body[k] is not None}
            item = self.store.update_item(m.group(1), int(user["id"]), int(m.group(2)), **fields)
            if item is None:
                self.h._error(404, "item not found")
                return True
            session = self.store.get_session(m.group(1), int(user["id"]))
            self.h._json({"item": item, "session": self._session_view(session) if session else {}})
            return True
        self.h._error(404, "unknown API endpoint")
        return True

    def handle_delete(self, path: str) -> bool:
        user = self._require_user()
        if not user:
            return True
        m = re.fullmatch(r"/api/sessions/([^/]+)", path)
        if m:
            if not self.store.delete_session(m.group(1), int(user["id"])):
                self.h._error(404, "session not found")
            else:
                self.assistant.cancel(m.group(1))
                self.h._json({"ok": True})
            return True
        m = re.fullmatch(r"/api/sessions/([^/]+)/items/(\d+)", path)
        if m:
            if not self.store.delete_item(m.group(1), int(user["id"]), int(m.group(2))):
                self.h._error(404, "item not found")
            else:
                session = self.store.get_session(m.group(1), int(user["id"]))
                self.h._json({"ok": True, "session": self._session_view(session) if session else {}})
            return True
        m = re.fullmatch(r"/api/feedback/([0-9a-f]{12,32})", path)
        if m:
            return self._feedback_delete(user, m.group(1))
        m = re.fullmatch(r"/api/tokens/(\d+)", path)
        if m:
            if self._require_account_owner() is None:
                return True
            if not self.store.revoke_api_token(int(user["id"]), int(m.group(1))):
                self.h._error(404, "token not found")
            else:
                self.h._json({"ok": True})
            return True
        self.h._error(404, "unknown API endpoint")
        return True

    def _feedback_patch(self, user: Dict[str, Any], fid: str, body: Dict[str, Any]) -> bool:
        row = self.store.update_feedback(
            fid, int(user["id"]), body, allow_admin=self.store.is_admin_user(user)
        )
        if row is None:
            self.h._error(404, "feedback not found")
        else:
            self.h._json({"feedback": self._feedback_view(row, full=True)})
        return True

    def _feedback_delete(self, user: Dict[str, Any], fid: str) -> bool:
        if self.store.delete_feedback(fid, int(user["id"]), allow_admin=self.store.is_admin_user(user)):
            self.h._json({"ok": True})
        else:
            self.h._error(404, "feedback not found")
        return True

    # ---- feedback / continuous improvement -------------------------------
    @staticmethod
    def _feedback_view(f: Dict[str, Any], full: bool = True) -> Dict[str, Any]:
        keys = ("id", "session_id", "user_message_id", "assistant_message_id", "rating", "comment",
                "suggested_answer", "status", "include_in_training", "created_at", "updated_at")
        out = {k: f.get(k) for k in keys}
        out["has_suggestion"] = bool((f.get("suggested_answer") or "").strip())
        if full:
            out["question"] = f.get("question") or ""
            out["answer"] = f.get("answer") or ""
            out["source_url"] = f.get("source_url") or ""
            out["model"] = f.get("model") or ""
        return out

    def _pair_from_session(self, session: Dict[str, Any], question_hint: str = "", assistant_message_id: Optional[int] = None):
        msgs = self.store.list_messages(session["id"], int(session["user_id"]), limit=1000)
        chosen_user = None
        chosen_assistant = None
        if assistant_message_id is not None:
            for i, m in enumerate(msgs):
                if m["role"] == "assistant" and int(m["id"]) == int(assistant_message_id):
                    chosen_assistant = m
                    for prev in reversed(msgs[:i]):
                        if prev["role"] == "user":
                            chosen_user = prev
                            break
                    break
        elif question_hint.strip():
            qn = " ".join(question_hint.lower().split())
            for i, m in enumerate(msgs):
                if m["role"] != "user":
                    continue
                mn = " ".join((m["content"] or "").lower().split())
                if qn in mn or mn in qn:
                    chosen_user = m
                    for nxt in msgs[i + 1:]:
                        if nxt["role"] == "assistant":
                            chosen_assistant = nxt
                            break
                        if nxt["role"] == "user":
                            break
                    break
        else:
            for i in range(len(msgs) - 1, -1, -1):
                if msgs[i]["role"] == "user":
                    chosen_user = msgs[i]
                    for nxt in msgs[i + 1:]:
                        if nxt["role"] == "assistant":
                            chosen_assistant = nxt
                            break
                    break
        return chosen_user, chosen_assistant

    def _feedback_from_link(self, url: str, user: Dict[str, Any], question_hint: str, assistant_message_id: Optional[int]):
        parts = urlsplit(url.strip())
        if parts.scheme and parts.scheme not in ("http", "https"):
            raise ValueError("chat_url must be an http(s) link")
        query = parse_qs(parts.query)
        sid = (query.get("c") or [""])[0]
        slug_m = re.search(r"/share/([\w-]+)", parts.path)
        session = None
        if sid and re.fullmatch(r"[A-Za-z0-9_-]{4,80}", sid):
            session = self.store.get_accessible_session(sid, int(user["id"]))
        elif slug_m:
            session = self.store.get_public_session(slug_m.group(1))
        if session is not None:
            session["user_id"] = int(session["user_id"])
            u, a = self._pair_from_session(session, question_hint, assistant_message_id)
            sid_out = session["id"]
        else:
            # Never reveal private session contents to non-owners; still allow
            # saving the question and good answer the user typed.
            sid_out = sid if re.fullmatch(r"[A-Za-z0-9_-]{4,80}", sid or "") else ""
            u = a = None
        return session is not None, sid_out, u, a

    def _handle_feedback_post(self, user: Dict[str, Any]) -> bool:
        if self._limited(f"feedback:{user['id']}", 40, 60, "too many feedback submissions; wait a minute"):
            return True
        body = self.h._read_json(256 * 1024) or {}
        if not isinstance(body, dict):
            raise ValueError("JSON object required")
        user_id = int(user["id"])
        chat_url = str(body.get("chat_url") or "")[:500].strip()
        question = str(body.get("question") or "")
        answer = str(body.get("answer") or "")
        good_answer = body.get("good_answer", body.get("suggested_answer"))
        suggested_answer = str(good_answer if good_answer is not None else "")
        comment = str(body.get("comment") or "")
        rating = str(body.get("rating") or "")
        sid = str(body.get("session_id") or "")
        am_id = body.get("assistant_message_id")
        um_id = body.get("user_message_id")
        am_id = int(am_id) if isinstance(am_id, int) or str(am_id or "").isdigit() else None
        um_id = int(um_id) if isinstance(um_id, int) or str(um_id or "").isdigit() else None

        if chat_url:
            found, link_sid, u, a = self._feedback_from_link(chat_url, user, question, am_id)
            sid = sid or link_sid
            if found:
                if not question.strip() and u:
                    question = u["content"]
                    um_id = um_id or u["id"]
                elif u and not um_id:
                    um_id = u["id"]
                if not answer and a:
                    answer = a["content"]
                    am_id = am_id or a["id"]
                elif a and not am_id:
                    am_id = a["id"]
            if not question.strip() or not suggested_answer.strip():
                if not (question.strip() and (rating in ("up", "down") or comment.strip())):
                    raise ValueError("import from chat link needs question and good_answer (suggested_answer)")

        if sid and (not question.strip() or (not answer and am_id)):
            session = self.store.get_session(sid, user_id)
            if session:
                session["user_id"] = user_id
                u, a = self._pair_from_session(session, question, am_id)
                if u and not question.strip():
                    question = u["content"]
                    um_id = um_id or u["id"]
                if a and not answer:
                    answer = a["content"]
                    am_id = am_id or a["id"]

        if not question.strip():
            raise ValueError("question is required")
        if not (rating.strip() or comment.strip() or suggested_answer.strip()):
            raise ValueError("provide a rating, comment, or suggested answer")
        source_url = chat_url or (f"{self.h._base_url()}/?c={sid}" if sid else "")
        fid = str(body.get("id") or "") or None
        row = self.store.upsert_feedback(
            user_id, question, answer,
            session_id=sid, user_message_id=um_id, assistant_message_id=am_id,
            rating=rating, comment=comment, suggested_answer=suggested_answer,
            status="new", include_in_training=bool(body.get("include_in_training", True)),
            source_url=source_url, model=str(body.get("model") or "")[:120], feedback_id=fid,
        )
        self.h._json({"feedback": self._feedback_view(row, full=True)}, status=200 if fid else 201)
        return True

    # ---- artifacts / public sharing -------------------------------------
    def _handle_artifact_content(self, artifact_id: str, slug: str = "") -> bool:
        if slug:
            artifact = self.store.get_artifact_public(slug, artifact_id)
        else:
            user = self._require_user()
            if not user:
                return True
            artifact = self.store.get_artifact(artifact_id, int(user["id"]))
        if artifact is None:
            self.h._error(404, "artifact not found")
            return True
        root = Path(self.assistant.artifacts_root or os.environ.get("MAKTABA_ARTIFACTS_ROOT", "/data/maktaba/user-artifacts")).resolve()
        file_path = Path(str(artifact.get("file_path") or "")).resolve()
        if root not in file_path.parents or not file_path.is_file():
            self.h._error(404, "artifact file not found")
            return True
        self.h._send_file_range(file_path, str(artifact.get("mime") or "application/octet-stream"),
                                str(artifact.get("filename") or file_path.name), public=bool(slug))
        return True

    def _public_session(self, slug: str) -> Optional[Dict[str, Any]]:
        session = self.store.get_public_session(slug)
        if session is None:
            self.h._error(404, "share not found")
            return None
        user_id = int(session["user_id"])
        return {
            **{k: session.get(k) for k in ("title", "summary", "language", "owner_name", "share_slug", "created_at", "updated_at")},
            "public_url": f"/share/{slug}",
            "items": [self._item_view(i, slug) for i in self.store.list_items(session["id"], user_id)],
            "artifacts": [self._artifact_view(a, f"/api/public/sessions/{slug}/artifacts") for a in self.store.list_artifacts(session["id"], user_id)],
        }

    def _handle_share_page(self, slug: str, item_id: Optional[str]) -> bool:
        if self._public_limited("collection"):
            return True
        if self.store.get_public_session(slug) is None:
            self.h.send_html("share-missing.html", status=404)
        elif item_id:
            self.h.send_html("reader.html")
        else:
            self.h.send_html_text(share_page.render(self._public_session(slug), self.h._base_url()))
        return True

    def _handle_agent_card(self) -> bool:
        from maktaba.protocols import a2a_agent_card
        self.h._json(a2a_agent_card(self.h._base_url()))
        return True


_READER_ROUTES = {
    "/api/reader": "page", "/api/reader/info": "info", "/api/reader/search": "search", "/api/page-image": "image",
}
