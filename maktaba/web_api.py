"""HTTP handlers for the chat-first assistant: auth, sessions, collections, artifacts, public sharing."""
from __future__ import annotations

import html
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, quote, urlsplit

from maktaba import auth as google_auth
from maktaba.accounts import SUPPORTED_LANGS, GENDERS
from maktaba.agent_tools import AgentToolbox, ToolError, TOOL_DEFS

SESSION_COOKIE = "maktaba_session"


def _safe_filename(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", value or "download").strip("-") or "download"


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
        toolbox = AgentToolbox(
            self.store, self.user, sid, catalog=self.assistant.catalog, library=self.assistant.library,
            search=self.assistant.search, base_url=self.base_url, artifacts_root=self.assistant.artifacts_root,
        )
        return toolbox.call_tool(name, args)


class UserA2AService:
    """A2A service adapter over the chat assistant, scoped to one bearer user."""

    def __init__(self, assistant: Any, store: Any, user: Dict[str, Any]):
        self.assistant = assistant
        self.store = store
        self.user = user
        self.user_id = int(user["id"])

    def handle_message(self, text: str, context: Dict[str, Any]) -> Dict[str, Any]:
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
        result = self.assistant.handle_message(self.user, sid, text, language=self.user.get("language"))
        session = result.get("session") or {}
        return {
            "reply": result.get("reply") or "",
            "session_id": sid,
            "artifacts": session.get("artifacts") or [],
            "tool_events": result.get("tool_events") or [],
        }


class AssistantWebAPI:
    def __init__(self, handler: Any):
        self.h = handler
        self.store = handler.store  # type: ignore[attr-defined]
        self.assistant = handler.assistant  # type: ignore[attr-defined]

    # ---- helpers ---------------------------------------------------------
    def _session_view(self, session: Dict[str, Any], include_messages: bool = True) -> Dict[str, Any]:
        if session is None:
            return {}
        out = dict(session)
        out["is_public"] = bool(out.get("is_public"))
        if out.get("share_slug"):
            out["public_url"] = "/share/" + str(out["share_slug"])
        else:
            out["public_url"] = ""
        if include_messages:
            out["messages"] = self.store.list_messages(out["id"], int(out["user_id"]))
            out["items"] = self.store.list_items(out["id"], int(out["user_id"]))
            out["artifacts"] = self.store.list_artifacts(out["id"], int(out["user_id"]))
        return out

    def _user_safe(self, user: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not user:
            return None
        return {k: user.get(k) for k in ("id", "email", "name", "picture", "language", "gender", "created_at", "last_login_at")}

    def _set_session_cookie(self, raw: str) -> str:
        proto = (self.h.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
        secure = proto == "https" or "trycloudflare.com" in (self.h.headers.get("Host") or "").lower() or (self.h.headers.get("Host") or "").lower().endswith(".maktaba.stream")
        parts = [f"{SESSION_COOKIE}={raw}", "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=2592000"]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)

    def _clear_session_cookie(self) -> str:
        return f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"

    def _redirect(self, location: str) -> None:
        self.h.send_response(302)
        self.h.send_header("Location", location)
        self.h.send_header("Cache-Control", "no-store")
        self.h.send_header("Content-Length", "0")
        self.h.end_headers()

    def _require_user(self) -> Optional[Dict[str, Any]]:
        user = self.h._current_user()
        if user is None:
            self.h._error(401, "authentication required")
            return None
        return user

    def _rate_limit_ok(self, key: str, limit: int, window: float) -> bool:
        now = time.time()
        lock = getattr(self.h.server, "rate_lock", None)
        store = getattr(self.h.server, "rate_limits", None)
        if lock is None or store is None:
            return True
        with lock:
            bucket = store.setdefault(key, [])
            bucket[:] = [t for t in bucket if now - t < window]
            if len(bucket) >= limit:
                return False
            bucket.append(now)
        return True

    # ---- login/auth endpoints -------------------------------------------
    def handle_google_login(self, query: Dict[str, list]) -> bool:
        if not google_auth.google_configured():
            self._redirect("/?auth_error=google_not_configured")
            return True
        next_path = google_auth.sanitize_next((query.get("next") or ["/"])[0])
        try:
            info = google_auth.start_login(self.h._base_url(), next_path)
        except Exception as exc:
            self._redirect("/?auth_error=" + quote(str(exc)[:120]))
            return True
        self.store.create_oauth_state(
            info["state"], info["nonce"], info["code_verifier"], info["redirect_uri"], next_path,
        )
        self._redirect(info["url"])
        return True

    def handle_google_callback(self, query: Dict[str, list]) -> bool:
        if query.get("error"):
            self._redirect("/?auth_error=" + quote((query.get("error") or ["google_denied"])[0][:100]))
            return True
        state = (query.get("state") or [""])[0]
        code = (query.get("code") or [""])[0]
        record = self.store.consume_oauth_state(state)
        if record is None:
            self._redirect("/?auth_error=invalid_state")
            return True
        try:
            profile = google_auth.finish_login(code, record["code_verifier"], record["redirect_uri"], record["nonce"])
            user = self.store.upsert_google_user(
                profile["google_sub"], profile["email"], profile["name"], profile["picture"], profile["locale"],
            )
            raw_token = self.store.ensure_default_api_token(int(user["id"]))
            raw_session = self.store.create_auth_session(int(user["id"]), bootstrap_token=raw_token)
        except Exception as exc:
            self._redirect("/?auth_error=" + quote((str(exc) or "login_failed")[:120]))
            return True
        self.h.send_response(302)
        self.h.send_header("Location", google_auth.sanitize_next(record.get("next_path")))
        self.h.send_header("Set-Cookie", self._set_session_cookie(raw_session))
        self.h.send_header("Cache-Control", "no-store")
        self.h.send_header("Content-Length", "0")
        self.h.end_headers()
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
            user = self._require_user()
            if not user:
                return True
            self.h._json({"tokens": self.store.list_api_tokens(int(user["id"]))})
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
            return self._handle_artifact_content(m.group(1), public=False)
        if path == "/api/public/sessions" or path.startswith("/api/public/sessions/"):
            return self._handle_public_session(path)
        m = re.fullmatch(r"/api/public/artifacts/([^/]+)/content", path)
        if m:
            return self._handle_artifact_content(m.group(1), public=True)
        if path.startswith("/share/"):
            return self._handle_share_page(path)
        if path == "/.well-known/agent-card.json":
            return self._handle_agent_card()
        return False

    def _handle_auth_me(self) -> bool:
        cookie = self.h._cookies().get(SESSION_COOKIE, "")
        bearer = self.h._bearer_token()
        user = None
        token_once = None
        if cookie:
            user = self.store.get_user_by_auth_session(cookie, include_bootstrap=True)
            if user and user.get("_bootstrap_token"):
                token_once = user.pop("_bootstrap_token")
                self.store.clear_bootstrap_token(user.get("_session_hash") or "")
        elif bearer:
            user = self.store.get_user_by_api_token(bearer)
        if user is None and self.h._basic_authorized():
            user = self.h._ensure_local_admin_user()
        self.h._json({
            "authenticated": bool(user),
            "google_configured": google_auth.google_configured(),
            "dev_login": google_auth.dev_login_enabled(),
            "admin_login": bool(os.environ.get("MAKTABA_AUTH_PASSWORD")),
            "user": self._user_safe(user),
            "api_token_once": token_once,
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
        if path == "/api/me":
            return self._handle_update_me()
        if path == "/api/tokens":
            user = self._require_user()
            if not user:
                return True
            if not self._rate_limit_ok(f"token:create:{int(user['id'])}", 10, 60):
                self.h._error(429, "token rate limit exceeded")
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
            if not self._rate_limit_ok(f"chat:{int(user['id'])}", 20, 60):
                self.h._error(429, "chat rate limit exceeded; try again shortly")
                return True
            result = self.assistant.handle_message(user, m.group(1), message, language=body.get("language"))
            self.h._json(result)
            return True
        m = re.fullmatch(r"/api/sessions/([^/]+)/items", path)
        if m:
            user = self._require_user()
            if not user:
                return True
            body = self.h._read_json(256 * 1024)
            if not isinstance(body, dict):
                raise ValueError("JSON object required")
            item = self.store.add_item(m.group(1), int(user["id"]), **body)
            if item is None:
                self.h._error(404, "session not found")
                return True
            session = self.store.get_session(m.group(1), int(user["id"]))
            self.h._json({"item": item, "session": self._session_view(session) if session else {}})
            return True
        m = re.fullmatch(r"/api/sessions/([^/]+)/share", path)
        if m:
            user = self._require_user()
            if not user:
                return True
            body = self.h._read_json(32 * 1024) or {}
            public = bool(body.get("public", True)) if isinstance(body, dict) else True
            session = self.store.set_session_public(m.group(1), int(user["id"]), public)
            if session is None:
                self.h._error(404, "session not found")
                return True
            self.h._json({"session": self._session_view(session)})
            return True
        return False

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
        service = UserA2AService(self.assistant, self.store, user)
        result = handle_a2a(payload, service=service, task_store=self.store, user=user, base_url=self.h._base_url(), a2a_version=header_version)
        if result is None:
            self.h._send(202, b"", "application/json; charset=utf-8", extra={"A2A-Version": "1.0"})
            return True
        self.h._json(result, extra={"A2A-Version": "1.0"})
        return True

    def _handle_basic_login(self) -> bool:
        import hmac as _hmac
        client = self.h.client_address[0] if getattr(self.h, "client_address", None) else "unknown"
        if not self._rate_limit_ok(f"basic-login:{client}", 10, 300):
            self.h._error(429, "too many login attempts; try again later")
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
        if not (_hmac.compare_digest(username, expected_user) and _hmac.compare_digest(password, expected_pass)):
            self.h._error(401, "invalid username or password")
            return True
        user = self.h._ensure_local_admin_user()
        raw_token = self.store.ensure_default_api_token(int(user["id"]))
        raw_session = self.store.create_auth_session(int(user["id"]), bootstrap_token=raw_token)
        self.h._json({"user": self._user_safe(user), "api_token_once": raw_token},
                     extra={"Set-Cookie": self._set_session_cookie(raw_session)})
        return True

    def _handle_dev_login(self) -> bool:
        if not google_auth.dev_login_enabled():
            self.h._error(404, "dev login is disabled")
            return True
        client = self.h.client_address[0] if getattr(self.h, "client_address", None) else "unknown"
        if not self._rate_limit_ok(f"dev-login:{client}", 20, 300):
            self.h._error(429, "too many login attempts; try again later")
            return True
        body = self.h._read_json(32 * 1024) or {}
        if not isinstance(body, dict):
            raise ValueError("JSON object required")
        email = str(body.get("email") or "dev@localhost").strip().lower()
        if "@" not in email:
            email = email + "@localhost"
        name = str(body.get("name") or email.split("@")[0])[:120]
        user = self.store.upsert_google_user("dev:" + email, email, name, "", "")
        raw_token = self.store.ensure_default_api_token(int(user["id"]))
        raw_session = self.store.create_auth_session(int(user["id"]), bootstrap_token=raw_token)
        self.h._json({"user": self._user_safe(user), "api_token_once": raw_token},
                     extra={"Set-Cookie": self._set_session_cookie(raw_session)})
        return True

    def _handle_update_me(self) -> bool:
        user = self._require_user()
        if not user:
            return True
        body = self.h._read_json(32 * 1024)
        if not isinstance(body, dict):
            raise ValueError("JSON object required")
        fields = {k: body[k] for k in ("name", "language", "gender") if k in body and body[k] is not None}
        updated = self.store.update_user(int(user["id"]), **fields)
        self.h._json({"user": self._user_safe(updated)})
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
        m = re.fullmatch(r"/api/sessions/([^/]+)", path)
        if m:
            session_id = m.group(1)
            if "is_public" in body and body.get("is_public") is not None:
                session = self.store.set_session_public(session_id, int(user["id"]), bool(body["is_public"]))
            else:
                fields = {k: body[k] for k in ("title", "summary", "language", "gender") if k in body and body[k] is not None}
                session = self.store.update_session(session_id, int(user["id"]), **fields)
            if session is None:
                self.h._error(404, "session not found")
                return True
            self.h._json({"session": self._session_view(session)})
            return True
        m = re.fullmatch(r"/api/sessions/([^/]+)/items/([^/]+)", path)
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
                self.h._json({"ok": True})
            return True
        m = re.fullmatch(r"/api/sessions/([^/]+)/items/([^/]+)", path)
        if m:
            if not self.store.delete_item(m.group(1), int(user["id"]), int(m.group(2))):
                self.h._error(404, "item not found")
            else:
                session = self.store.get_session(m.group(1), int(user["id"]))
                self.h._json({"ok": True, "session": self._session_view(session) if session else {}})
            return True
        m = re.fullmatch(r"/api/tokens/([^/]+)", path)
        if m:
            if not self.store.revoke_api_token(int(user["id"]), int(m.group(1))):
                self.h._error(404, "token not found")
            else:
                self.h._json({"ok": True})
            return True
        self.h._error(404, "unknown API endpoint")
        return True

    # ---- artifacts / public sharing -------------------------------------
    def _handle_artifact_content(self, artifact_id: str, public: bool) -> bool:
        if public:
            artifact = self.store.get_artifact_public(artifact_id)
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
                                str(artifact.get("filename") or file_path.name), public=public)
        return True

    def _handle_public_session(self, path: str) -> bool:
        m = re.fullmatch(r"/api/public/sessions/([^/]+)", path)
        if not m:
            self.h._error(404, "share not found")
            return True
        session = self.store.get_public_session(m.group(1))
        if session is None:
            self.h._error(404, "share not found")
            return True
        items = self.store.list_items(session["id"], int(session["user_id"]))
        artifacts = self.store.list_artifacts(session["id"], int(session["user_id"]))
        public_items = [{k: item.get(k) for k in ("id", "kind", "lang", "book_id", "title", "author", "page_start", "page_end", "note", "text", "created_at")} for item in items]
        public_artifacts = [{
            "id": art["id"], "kind": art.get("kind"), "title": art.get("title"),
            "mime": art.get("mime"), "filename": art.get("filename"), "size": art.get("size"),
            "created_at": art.get("created_at"), "meta": art.get("meta") or {},
            "url": f"/api/public/artifacts/{art['id']}/content",
        } for art in artifacts]
        self.h._json({"session": {
            "id": session["id"], "title": session.get("title") or "Shared collection",
            "summary": session.get("summary") or "", "language": session.get("language"),
            "owner_name": session.get("owner_name"), "owner_picture": session.get("owner_picture"),
            "is_public": True, "share_slug": session.get("share_slug"),
            "public_url": "/share/" + str(session.get("share_slug")),
            "created_at": session.get("created_at"), "updated_at": session.get("updated_at"),
            "items": public_items, "artifacts": public_artifacts,
        }})
        return True

    def _handle_share_page(self, path: str) -> bool:
        m = re.fullmatch(r"/share/([^/]+)", path)
        if not m:
            self.h._error(404, "share not found")
            return True
        session = self.store.get_public_session(m.group(1))
        if session is None:
            self.h._error(404, "share not found")
            return True
        items = self.store.list_items(session["id"], int(session["user_id"]))
        artifacts = self.store.list_artifacts(session["id"], int(session["user_id"]))
        e = html.escape
        title = e(str(session.get("title") or "Shared collection"))
        owner = e(str(session.get("owner_name") or "Al-Maktaba user"))
        summary = e(str(session.get("summary") or ""))
        item_html = []
        for item in items:
            heading = e(str(item.get("title") or item.get("book_id") or "Untitled"))
            meta = e(" · ".join(str(x) for x in [item.get("author"), ("pages %s-%s" % (item.get("page_start"), item.get("page_end") or item.get("page_start"))) if item.get("page_start") else ""] if x))
            note = e(str(item.get("note") or ""))
            text = e(str(item.get("text") or ""))[:4000]
            item_html.append(f'<article class="share-item"><span class="badge">{e(str(item.get("kind") or "book"))}</span><h3>{heading}</h3>' + (f'<p class="meta">{meta}</p>' if meta else "") + (f'<p>{note}</p>' if note else "") + (f'<blockquote><pre>{text}</pre></blockquote>' if text else "") + "</article>")
        artifact_html = []
        for art in artifacts:
            url = "/api/public/artifacts/" + quote(str(art["id"])) + "/content"
            kind = str(art.get("kind") or "file")
            name = e(str(art.get("title") or art.get("filename") or "Artifact"))
            mime = str(art.get("mime") or "")
            if mime.startswith("audio/"):
                body = f'<audio controls preload="metadata" src="{url}"></audio>'
            elif mime.startswith("video/"):
                body = f'<video controls preload="metadata" src="{url}"></video>'
            else:
                body = f'<a class="share-download" href="{url}" target="_blank" rel="noopener">Download / open {e(str(art.get("filename") or kind))}</a>'
            artifact_html.append(f'<article class="share-artifact"><span class="badge">{e(kind)}</span><h3>{name}</h3>{body}</article>')
        doc = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · Al-Maktaba</title><link rel="stylesheet" href="/static/assistant.css"></head><body class="share-page">
<main class="share-wrap"><header class="share-header"><p class="eyebrow">Al-Maktaba shared collection</p><h1>{title}</h1><p class="share-owner">Curated by {owner}</p>{f'<p class="share-summary">{summary}</p>' if summary else ''}</header>
<section><h2>Collection items</h2>{''.join(item_html) or '<p>No items yet.</p>'}</section>
<section><h2>Artifacts</h2>{''.join(artifact_html) or '<p>No artifacts yet.</p>'}</section>
<footer><a href="/">Open Al-Maktaba assistant</a></footer></main></body></html>"""
        self.h._send(200, doc.encode("utf-8"), "text/html; charset=utf-8")

    def _handle_agent_card(self) -> bool:
        try:
            from maktaba.protocols import a2a_agent_card
            card = a2a_agent_card(self.h._base_url())
        except Exception:
            card = {
                "name": "Al-Maktaba Curation Agent",
                "description": "Curates personal Islamic library collections and generates reading artifacts.",
                "url": self.h._base_url() + "/a2a",
                "version": "1.0.0",
                "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": False},
                "defaultInputModes": ["text/plain"],
                "defaultOutputModes": ["text/plain", "application/json"],
            }
        self.h._json(card)
        return True
