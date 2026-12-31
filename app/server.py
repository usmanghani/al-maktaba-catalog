#!/usr/bin/env python3
"""HTTP API + web UI for the Al-Maktaba catalog.

Standard library only (no dependencies). Run:
  python3 app/server.py --db catalog.sqlite --host 127.0.0.1 --port 8080
"""

from __future__ import annotations

import argparse
import base64
import hmac
import importlib
import hashlib
import ipaddress
import json
import mimetypes
import os
import re
import sqlite3
import subprocess
import sys
import threading
import traceback
from datetime import date as _date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from maktaba.catalog import Catalog  # noqa: E402
from maktaba.library import Library  # noqa: E402
from maktaba.search import LibrarySearch  # noqa: E402
from maktaba.accounts import AccountStore  # noqa: E402
from maktaba.auth import google_configured  # noqa: E402
from maktaba.documents import Documents  # noqa: E402
from maktaba.page_render import trim_cache  # noqa: E402
from maktaba.protocols import MAX_RPC_BATCH  # noqa: E402
from maktaba.ratelimit import RateLimiter  # noqa: E402
from maktaba.agent import AssistantService  # noqa: E402
from maktaba.web_api import AssistantWebAPI, SESSION_COOKIE  # noqa: E402
from maktaba.eval_store import EvalStore, EvalError  # noqa: E402
from maktaba.eval_backend import make_store as make_eval_store, book_coverage, book_page_text, book_text_export  # noqa: E402

STATIC_DIR = Path(__file__).resolve().parent / "static"
PLUGINS_DIR = REPO_ROOT / "plugins"

DEFAULT_AUDIO_DIR = "/data/maktaba/audio"
DEFAULT_BASE_URL = "http://127.0.0.1:8080"
SUPPORTED_LANGS = ("ur", "ar", "en", "hi")
GENDERS = ("male", "female")
PROFILE_MAX_AGE = 31536000
TTS_MAX_CHARS = 5000

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".ico": "image/x-icon",
    ".mp3": "audio/mpeg",
    ".xml": "application/rss+xml; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
}


# Scripts, styles and data come only from this site.  Inline styles are allowed
# because the classic catalog and the offline page use them; inline scripts are not.
CONTENT_SECURITY_POLICY = "; ".join((
    # Cloudflare adds its analytics script to pages served through the tunnel.
    "default-src 'self'", "script-src 'self' https://static.cloudflareinsights.com", "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data: https://*.googleusercontent.com", "media-src 'self' blob:", "font-src 'self'",
    "connect-src 'self' https://cloudflareinsights.com", "frame-src 'self'", "frame-ancestors 'self'", "object-src 'none'",
    "base-uri 'none'", "form-action 'self'",
))
# Endpoints meant to be called from other origins; none of them use cookies.
CORS_PATHS = ("/feed/", "/audio/daily/", "/.well-known/", "/openapi.json", "/llms.txt", "/api/health", "/mcp", "/a2a")
NOINDEX_PATHS = (
    "/api/reader", "/api/library/search", "/api/page-image", "/api/notebook/export", "/api/chat", "/api/download",
    "/api/sessions", "/api/me", "/api/tokens", "/api/artifacts", "/api/public/", "/api/shared/", "/api/auth/", "/auth/",
    "/read", "/share/",
)
# Requests per minute for each signed-in person.
ROUTE_LIMITS = {
    "/api/notebook/export": 30, "/api/download": 20, "/api/chat": 30, "/api/library/search": 60,
    "/api/reader": 300, "/api/reader/info": 120, "/api/reader/search": 60, "/api/page-image": 600,
    "/mcp": 120, "/a2a": 60,
}
MAX_EXPORT_PAGES = 1000
MAX_EXPORT_SCAN = 3000
_ASSET_REF = re.compile(r'(?<=")/static/([\w.-]+\.(?:js|css))(?=")')


def asset_version(name: str) -> str:
    """Content hash used in asset URLs so browsers and Cloudflare never serve a stale script."""
    path = STATIC_DIR / name
    stamp = path.stat().st_mtime_ns
    cached = _ASSET_VERSIONS.get(name)
    if cached is None or cached[0] != stamp:
        cached = (stamp, hashlib.sha256(path.read_bytes()).hexdigest()[:12])
        _ASSET_VERSIONS[name] = cached
    return cached[1]


_ASSET_VERSIONS: Dict[str, Tuple[int, str]] = {}


def parse_byte_range(value: str, size: int) -> Optional[Tuple[int, int]]:
    """Parse a single HTTP Range header. Returns (start, end) inclusive or None."""
    value = (value or "").strip()
    if not value.lower().startswith("bytes=") or size <= 0:
        return None
    spec = value[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    try:
        if start_s == "":
            if end_s == "":
                return None
            suffix = int(end_s)
            if suffix <= 0:
                return None
            start = max(0, size - suffix)
            end = size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s else size - 1
    except ValueError:
        return None
    if start < 0 or start >= size or end < start:
        return None
    return start, min(end, size - 1)


class CatalogHandler(BaseHTTPRequestHandler):
    server_version = "MaktabaCatalog/0.1"
    protocol_version = "HTTP/1.1"
    # Drops idle or deliberately slow connections; streamed replies ping more often than this.
    timeout = 120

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

    @property
    def store(self):
        return self.server.accounts  # type: ignore[attr-defined]

    @property
    def assistant(self):
        return self.server.assistant  # type: ignore[attr-defined]

    @property
    def documents(self) -> Documents:
        return self.server.documents  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self.server, "quiet", False):  # type: ignore[attr-defined]
            return
        # OAuth codes and state arrive in the query string and must not be logged.
        line = re.sub(r"(/auth/[^\s?]*)\?\S*", r"\1?[redacted]", fmt % args)
        sys.stderr.write("%s - %s\n" % (self.client_ip(), line))

    # Set before the first request is parsed, so early protocol errors can still be answered.
    headers = None
    _content_type = ""
    _body_read = False

    def parse_request(self) -> bool:
        self._body_read = False
        return super().parse_request()

    def handle_expect_100(self) -> bool:
        self.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        return True

    def client_ip(self) -> str:
        """Visitor address; Cloudflare's header counts only on the local tunnel connection."""
        peer = self.client_address[0]
        if peer in ("127.0.0.1", "::1") and getattr(self, "headers", None):
            forwarded = (self.headers.get("CF-Connecting-IP") or "").strip()
            if re.fullmatch(r"[0-9A-Fa-f.:]{3,45}", forwarded):
                return forwarded
        return peer

    def client_key(self) -> str:
        """Rate-limit identity: one IPv6 subscriber controls a whole /64."""
        address = self.client_ip()
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            return address
        return address if parsed.version == 4 else str(ipaddress.ip_network(f"{address}/64", strict=False).network_address)

    def _origin_ok(self) -> bool:
        origin = (self.headers.get("Origin") or "").strip()
        # Bearer tokens are never sent automatically by a browser, so they cannot be forged cross-site.
        if not origin or self._bearer_token():
            return True
        host = (self.headers.get("Host") or "").strip().lower()
        return bool(host) and urlsplit(origin).netloc.lower() == host

    def send_response(self, code: int, message: Optional[str] = None) -> None:
        self._content_type = ""
        super().send_response(code, message)

    def send_header(self, keyword: str, value: str) -> None:
        if keyword.lower() == "content-type":
            self._content_type = value
        super().send_header(keyword, value)

    def end_headers(self) -> None:
        headers = self.headers
        if headers is not None:
            unread = not self._body_read and (headers.get("Content-Length") or "0").strip() != "0"
            # Leftover body bytes would be parsed as the next request, which the
            # tunnel may be sending on behalf of a different visitor.
            if unread or headers.get("Transfer-Encoding"):
                self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        if self._content_type.startswith("text/html"):
            self.send_header("Content-Security-Policy", CONTENT_SECURITY_POLICY)
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if headers is not None and (headers.get("X-Forwarded-Proto") or "") == "https":
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        super().end_headers()

    def start_event_stream(self) -> None:
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store, no-transform")
        self.send_header("Connection", "close")
        self.end_headers()

    def send_html_text(self, text: str, status: int = 200) -> None:
        body = _ASSET_REF.sub(lambda m: f"{m.group(0)}?v={asset_version(m.group(1))}", text).encode("utf-8")
        self._send(status, body, CONTENT_TYPES[".html"])

    def send_html(self, name: str, status: int = 200) -> None:
        self.send_html_text((STATIC_DIR / name).read_text(encoding="utf-8"), status)

    def _begin_response(
        self,
        status: int,
        content_type: str,
        content_length: int,
        extra: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(content_length))
        cache_override = bool(extra and any(str(key).lower() == "cache-control" for key in extra))
        if not cache_override:
            self.send_header("Cache-Control", "no-store")
        path = urlsplit(self.path).path
        if path.startswith(CORS_PATHS):
            self.send_header("Access-Control-Allow-Origin", "*")
        # Full-text and personal responses are for interactive use, not indexing.
        if path.startswith(NOINDEX_PATHS) and not (extra and "X-Robots-Tag" in extra):
            self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        if extra:
            for key, value in extra.items():
                if isinstance(value, (list, tuple)):
                    for item in value:
                        self.send_header(key, str(item))
                else:
                    self.send_header(key, str(value))
        self.end_headers()

    def _send(self, status: int, body: bytes, content_type: str, extra: Optional[Dict[str, Any]] = None) -> None:
        self._begin_response(status, content_type, len(body), extra)
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, payload: Any, status: int = 200, extra: Optional[Dict[str, Any]] = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra=extra)

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status=status)

    def _base_url(self) -> str:
        host = (self.headers.get("Host") or "").strip()
        if not host:
            return DEFAULT_BASE_URL
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",", 1)[0].strip().lower()
        if proto not in ("http", "https"):
            proto = "https" if "trycloudflare.com" in host.lower() else "http"
        prefix = (self.headers.get("X-Forwarded-Prefix") or "").split(",", 1)[0].strip()
        if prefix:
            if not prefix.startswith("/"):
                prefix = "/" + prefix
            prefix = prefix.rstrip("/")
            if ".." in prefix or "//" in prefix or not re.fullmatch(r"/[A-Za-z0-9._~/-]+", prefix):
                prefix = ""
        return f"{proto}://{host}{prefix}".rstrip("/")

    def _cookies(self) -> Dict[str, str]:
        result: Dict[str, str] = {}
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            key, sep, value = part.strip().partition("=")
            if not sep:
                continue
            key = key.strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] == '"':
                value = value[1:-1]
            if key:
                result[key] = unquote(value)
        return result

    def _cookie_gender(self) -> Optional[str]:
        value = (self._cookies().get("maktaba_gender") or "").strip().lower()
        return value if value in GENDERS else None

    def _cookie_lang(self) -> Optional[str]:
        value = (self._cookies().get("maktaba_lang") or "").strip().lower()
        return value if value in SUPPORTED_LANGS else None

    def _profile(self) -> Dict[str, str]:
        return {
            "gender": self._cookie_gender() or "male",
            "language": self._cookie_lang() or "ur",
        }

    def _read_json(self, max_bytes: int = 1024 * 1024) -> Any:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            raise ValueError("missing Content-Length")
        try:
            length = int(raw_len)
        except (TypeError, ValueError):
            raise ValueError("invalid Content-Length")
        if length < 0:
            raise ValueError("invalid Content-Length")
        if length > max_bytes:
            self.close_connection = True
            raise ValueError("request body too large")
        raw = self.rfile.read(length) if length else b""
        self._body_read = True
        if not raw.strip():
            raise ValueError("empty JSON body")
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid JSON: {exc}")

    def _effective_gender(self, requested: Optional[str]) -> str:
        from maktaba import tts

        return tts.effective_gender(self._cookie_gender(), requested)

    @staticmethod
    def _param(query: Dict[str, list], name: str, default: Optional[str] = None) -> Optional[str]:
        values = query.get(name)
        if not values:
            return default
        return values[0]

    def _auth_configured(self) -> bool:
        return bool(os.environ.get("MAKTABA_AUTH_PASSWORD"))

    def _bearer_token(self) -> str:
        header = self.headers.get("Authorization") or ""
        return header[7:].strip() if header.lower().startswith("bearer ") else ""

    def _basic_authorized(self) -> bool:
        if not self._auth_configured():
            return False
        expected_user = os.environ.get("MAKTABA_AUTH_USER", "maktaba")
        expected_pass = os.environ.get("MAKTABA_AUTH_PASSWORD", "")
        header = self.headers.get("Authorization") or ""
        if not header.lower().startswith("basic "):
            return False
        failures = f"basic-auth:{self.client_key()}"
        limiter = self.server.limiter  # type: ignore[attr-defined]
        if limiter.blocked(failures, 20, 300) or limiter.blocked("admin-login-failures", 200, 3600):
            return False
        try:
            user, _, password = base64.b64decode(header.split(None, 1)[1].strip()).decode("utf-8").partition(":")
        except (ValueError, IndexError):
            return False
        if hmac.compare_digest(user.encode(), expected_user.encode()) and hmac.compare_digest(password.encode(), expected_pass.encode()):
            return True
        limiter.allow(failures, 20, 300)
        limiter.allow("admin-login-failures", 200, 3600)
        return False

    def _ensure_local_admin_user(self):
        email = os.environ.get("MAKTABA_ADMIN_EMAIL", "admin@localhost")
        # Shown on shared collections, so never the login name.
        return self.store.upsert_google_user("basic:admin", email, "Al-Maktaba", "", "")

    def _current_user(self) -> Optional[Dict[str, Any]]:
        bearer = self._bearer_token()
        if bearer:
            # An explicit but invalid token must not fall back to a cookie identity.
            return self.store.get_user_by_api_token(bearer)
        cookie = self._cookies().get(SESSION_COOKIE, "")
        user = self.store.get_user_by_auth_session(cookie) if cookie else None
        if user is None and self._basic_authorized():
            user = self._ensure_local_admin_user()
        return user

    def _public_path(self, path: str) -> bool:
        if path in (
            "/", "/assistant", "/read", "/favicon.ico", "/manifest.webmanifest", "/sw.js", "/offline.html",
            "/robots.txt", "/llms.txt", "/openapi.json", "/api/health", "/api/auth/me", "/api/auth/dev-login",
            "/api/auth/basic-login", "/auth/google/login", "/auth/google/callback", "/auth/logout", "/.well-known/agent-card.json",
        ):
            return True
        return path.startswith(("/static/", "/icons/", "/.well-known/", "/share/", "/api/public/", "/feed/", "/audio/daily/"))

    def _is_authorized(self) -> bool:
        path = urlsplit(self.path).path
        if self._public_path(path):
            return True
        if self._current_user() is not None:
            return True
        # A server with no sign-in method configured is a private, local one.
        return not self._auth_configured() and not google_configured()

    def _require_auth(self) -> bool:
        if self._is_authorized():
            return True
        path = urlsplit(self.path).path
        if path.startswith("/api/") or path in ("/mcp", "/a2a"):
            self._json({"error": "authentication required"}, status=401)
            return False
        if self.command == "GET" and "text/html" in (self.headers.get("Accept") or ""):
            self.send_response(302)
            self.send_header("Location", "/?" + urlencode({"next": self.path}))
        else:
            self.send_response(401)
            if self._auth_configured():
                self.send_header("WWW-Authenticate", 'Basic realm="Al-Maktaba", charset="UTF-8"')
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return False

    def _over_limit(self, path: str) -> bool:
        """Per-person ceiling on routes that render, export or fan out work."""
        limit = ROUTE_LIMITS.get(path)
        if limit is None:
            return False
        user = self._current_user()
        who = f"u{user['id']}" if user else self.client_key()
        if self.server.limiter.allow(f"{path}:{who}", limit, 60):  # type: ignore[attr-defined]
            return False
        self._error(429, "Too many requests. Wait a minute and try again.")
        return True

    def _send_file_range(self, file_path: Path, mime: str, filename: str, public: bool = False) -> None:
        size = file_path.stat().st_size
        base_headers: Dict[str, Any] = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "public, max-age=300" if public else "private, max-age=3600",
            "Content-Disposition": f'inline; filename="{filename}"',
        }
        range_header = self.headers.get("Range")
        if range_header:
            parsed = parse_byte_range(range_header, size)
            if parsed is None:
                self._begin_response(416, mime, 0, extra={**base_headers, "Content-Range": f"bytes */{size}"})
                return
            start, end = parsed
            status = 206
            length = end - start + 1
            extra = {**base_headers, "Content-Range": f"bytes {start}-{end}/{size}"}
        else:
            start, end = 0, size - 1
            status = 200
            length = size
            extra = base_headers
        self._begin_response(status, mime, length, extra=extra)
        if self.command == "HEAD" or length == 0:
            return
        with file_path.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        if urlsplit(self.path).path.startswith(CORS_PATHS):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, MCP-Protocol-Version, A2A-Version")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        if not self._require_auth():
            return
        parts = urlsplit(self.path)
        path = parts.path
        if self._over_limit(path):
            return
        query = parse_qs(parts.query, keep_blank_values=True)
        try:
            if AssistantWebAPI(self).handle_get(path, query):
                return
            if path == "/api/ocr-viewer/data":
                data_path = Path(os.environ.get("MAKTABA_OCR_VIEWER_DATA", "/data/maktaba/ocr-viewer/ocr-data.json"))
                if not data_path.is_file():
                    self._error(503, "OCR viewer data is not built yet")
                    return
                self._send(200, data_path.read_bytes(), "application/json; charset=utf-8", extra={"Cache-Control": "no-store"})
                return
            if path == "/api/ocr-viewer/book":
                lang = str((query.get("lang") or [""])[0])
                book_id = str((query.get("id") or query.get("book_id") or [""])[0])
                if not book_id:
                    self._error(400, "id is required")
                    return
                self._json(book_coverage(lang, book_id))
                return
            if path == "/api/ocr-viewer/page-text":
                lang = str((query.get("lang") or [""])[0])
                book_id = str((query.get("id") or query.get("book_id") or [""])[0])
                try:
                    pno = int((query.get("page") or ["1"])[0])
                except ValueError:
                    raise ValueError("page must be an integer")
                if not book_id or pno < 1:
                    raise ValueError("id and a positive page are required")
                result = book_page_text(lang, book_id, pno)
                if result is None:
                    self._error(404, "book not found")
                    return
                self._json(result)
                return
            if path == "/api/ocr-viewer/book-text":
                lang = str((query.get("lang") or [""])[0])
                book_id = str((query.get("id") or query.get("book_id") or [""])[0])
                if not book_id:
                    raise ValueError("id is required")
                out = book_text_export(lang, book_id)
                if out is None:
                    self._error(404, "book not found")
                    return
                fname, content = out
                self._send(200, content.encode("utf-8"), "text/plain; charset=utf-8", extra={
                    "Content-Disposition": f'attachment; filename="{fname}"',
                    "Cache-Control": "private, max-age=120",
                })
                return
            if self._handle_eval_api("GET", path, query):
                return
            if path.startswith("/api/"):
                self._handle_api(path, query)
            else:
                self._serve_static(path)
        except ValueError as exc:
            self._error(400, str(exc))
        except RuntimeError as exc:
            self._error(500, str(exc) or "internal server error")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:  # pragma: no cover - defensive
            traceback.print_exc()
            self._error(500, "internal server error")

    def do_POST(self) -> None:  # noqa: N802
        if not self._require_auth():
            return
        if not self._origin_ok():
            self._error(403, "cross-origin request rejected")
            return
        parts = urlsplit(self.path)
        path = parts.path
        if self._over_limit(path):
            return
        query = parse_qs(parts.query, keep_blank_values=True)
        try:
            if AssistantWebAPI(self).handle_post(path, query):
                return
            if self._handle_eval_api("POST", path, query):
                return
            if path == "/api/profile":
                self._handle_profile_post()
            elif path == "/api/chat":
                self._handle_chat_post()
            elif path == "/mcp":
                self._handle_mcp_post()
            else:
                self._error(404, "unknown API endpoint" if path.startswith("/api/") else "not found")
        except ValueError as exc:
            self._error(400, str(exc))
        except RuntimeError as exc:
            self._error(500, str(exc) or "internal server error")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:  # pragma: no cover - defensive
            traceback.print_exc()
            self._error(500, "internal server error")

    def do_PATCH(self) -> None:  # noqa: N802
        if not self._require_auth():
            return
        if not self._origin_ok():
            self._error(403, "cross-origin request rejected")
            return
        path = urlsplit(self.path).path
        try:
            if self._handle_eval_api("PATCH", path, {}):
                return
            if not AssistantWebAPI(self).handle_patch(path):
                self._error(404, "unknown API endpoint")
        except ValueError as exc:
            self._error(400, str(exc))
        except RuntimeError as exc:
            self._error(500, str(exc) or "internal server error")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:  # pragma: no cover
            traceback.print_exc()
            self._error(500, "internal server error")

    def do_DELETE(self) -> None:  # noqa: N802
        if not self._require_auth():
            return
        if not self._origin_ok():
            self._error(403, "cross-origin request rejected")
            return
        path = urlsplit(self.path).path
        try:
            if self._handle_eval_api("DELETE", path, {}):
                return
            if not AssistantWebAPI(self).handle_delete(path):
                self._error(404, "unknown API endpoint")
        except ValueError as exc:
            self._error(400, str(exc))
        except RuntimeError as exc:
            self._error(500, str(exc) or "internal server error")
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception:  # pragma: no cover
            traceback.print_exc()
            self._error(500, "internal server error")

    # -- OCR viewer eval-set management ------------------------------------
    def _eval_store(self) -> EvalStore:
        st = getattr(self.server, "eval_store", None)
        if st is None:
            root = Path(os.environ.get("MAKTABA_EVAL_STORE_DIR", "/data/maktaba/ocr-eval"))
            st = make_eval_store(root, os.environ.get("MAKTABA_LIBRARY_DB", "/data/maktaba/library.sqlite"))
            self.server.eval_store = st  # type: ignore[attr-defined]
        return st

    def _handle_eval_api(self, method: str, path: str, query: Dict[str, list]) -> bool:
        if not path.startswith("/api/eval/"):
            return False
        store = self._eval_store()
        try:
            if method == "GET" and path == "/api/eval/sets":
                self._json({"sets": store.list_sets()})
                return True
            if method == "POST" and path == "/api/eval/sets":
                body = self._read_json(64 * 1024) or {}
                if not isinstance(body, dict):
                    raise ValueError("JSON object required")
                entry = store.create_set(
                    str(body.get("name") or ""), str(body.get("description") or ""),
                    str(body.get("strategy") or "manual"), body.get("set_id"), body.get("tags"),
                )
                self._json({"set": entry}, status=201)
                return True
            m_img = re.fullmatch(r"/api/eval/images/([^/]+)", path)
            if method == "GET" and m_img:
                p = store.image_path(unquote(m_img.group(1)))
                if p is None:
                    self._error(404, "image not found")
                    return True
                self._send(200, p.read_bytes(), "image/jpeg", extra={"Cache-Control": "private, max-age=3600"})
                return True
            if method == "GET" and path == "/api/eval/prefill":
                lang = str((query.get("lang") or [""])[0])
                book_id = str((query.get("book_id") or query.get("id") or [""])[0])
                page_no = int((query.get("page") or ["1"])[0] or 1)
                self._json({"prefill": store.prefill(lang, book_id, page_no)})
                return True
            m = re.fullmatch(r"/api/eval/sets/([^/]+)(?:/(.*))?", path)
            if not m:
                self._error(404, "unknown eval endpoint")
                return True
            set_id = unquote(m.group(1))
            rest = m.group(2) or ""
            if not rest:
                if method == "GET":
                    self._json({"set": store.get_set(set_id)})
                elif method in ("PATCH", "POST"):
                    body = self._read_json(64 * 1024) or {}
                    self._json({"set": store.update_set(set_id, body)})
                elif method == "DELETE":
                    store.delete_set(set_id)
                    self._json({"ok": True})
                else:
                    self._error(405, "method not allowed")
                return True
            if rest == "export" and method == "GET":
                if (query.get("format") or [""])[0] == "zip":
                    data = store.export_zip_bytes(set_id)
                    fname = re.sub(r"[^A-Za-z0-9_.-]", "_", set_id)
                    self._send(200, data, "application/zip",
                               extra={"Content-Disposition": f'attachment; filename="{fname}.zip"'})
                else:
                    payload = json.dumps(store.export_manifest(set_id), ensure_ascii=False, indent=2).encode("utf-8")
                    fname = re.sub(r"[^A-Za-z0-9_.-]", "_", set_id)
                    self._send(200, payload, "application/json; charset=utf-8",
                               extra={"Content-Disposition": f'attachment; filename="{fname}-manifest.json"'})
                return True
            if rest == "items" and method == "POST":
                body = self._read_json(2 * 1024 * 1024) or {}
                if not isinstance(body, dict):
                    raise ValueError("JSON object required")
                item, created = store.add_item(set_id, body)
                self._json({"item": item, "created": created}, status=201 if created else 200)
                return True
            if rest == "import" and method == "POST":
                body = self._read_json(16 * 1024 * 1024) or {}
                if not isinstance(body, dict):
                    raise ValueError("JSON object required")
                items = body.get("items")
                if items is None and isinstance(body.get("pages"), list):
                    items = body.get("pages")
                if items is None and isinstance(body.get("manifest"), dict):
                    items = body["manifest"].get("pages")
                if items is None:
                    raise ValueError("items or pages array is required")
                result = store.import_items(set_id, items, replace=bool(body.get("replace", True)))
                self._json(result)
                return True
            m_re = re.fullmatch(r"items/([^/]+)/reimport", rest)
            if m_re and method == "POST":
                self._json({"item": store.reimport_item_text(set_id, unquote(m_re.group(1)))})
                return True
            m_it = re.fullmatch(r"items/([^/]+)", rest)
            if m_it:
                item_id = unquote(m_it.group(1))
                if method == "DELETE":
                    store.delete_item(set_id, item_id)
                    self._json({"ok": True})
                    return True
                if method in ("PATCH", "POST"):
                    body = self._read_json(2 * 1024 * 1024) or {}
                    if body.get("_method") == "DELETE":
                        store.delete_item(set_id, item_id)
                        self._json({"ok": True})
                        return True
                    self._json({"item": store.update_item(set_id, item_id, body)})
                    return True
            self._error(404, "unknown eval endpoint")
        except EvalError as exc:
            self._error(exc.status, str(exc))
        except ValueError as exc:
            self._error(400, str(exc) or "bad request")
        return True

    # -- API ---------------------------------------------------------------
    def _handle_api(self, path: str, query: Dict[str, list]) -> None:
        if path == "/api/profile":
            self._json(self._profile())
            return
        if path == "/api/daily":
            self._handle_daily(query)
            return
        if path in ("/api/tts", "/api/tts/stream"):
            user = self._current_user()
            who = user["id"] if user else self.client_key()
            limiter = self.server.limiter  # type: ignore[attr-defined]
            if not (limiter.allow(f"tts:{who}", 40, 60) and limiter.allow(f"tts-day:{who}", 400, 86400)):
                self._error(429, "Too much audio requested at once. Wait a moment and try again.")
                return
            (self._handle_tts if path == "/api/tts" else self._handle_tts_stream)(query)
            return
        if path == "/api/podcast/episodes":
            self._handle_podcast_episodes(query)
            return
        if path == "/api/notebook/export":
            self._handle_notebook_export(query)
            return
        if path == "/api/chat":
            message = (self._param(query, "message") or self._param(query, "q") or "").strip()
            if not message:
                raise ValueError("message is required")
            if len(message) > 2000:
                raise ValueError("message must be at most 2000 characters")
            lang = (self._param(query, "lang") or self._cookie_lang() or "ur").lower()
            if lang not in SUPPORTED_LANGS:
                lang = "ur"
            from maktaba.chat import handle_chat
            self._json(handle_chat(message, lang, self.catalog, self.library, base_url=self._base_url()))
            return
        if path == "/api/download":
            self._handle_download(query)
            return
        if path == "/api/mcp/discover":
            self._handle_mcp_discover()
            return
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
            # Prefer books that have an archived, readable copy in our library.
            result["books"].sort(key=lambda b: (0 if b.get("readable") else 1, -int(b.get("downloads") or 0)))
            self._json(result)
            return
        if path == "/api/book":
            lang = self._param(query, "lang", "ur") or "ur"
            book_id = self._param(query, "id")
            if not book_id:
                raise ValueError("missing required parameter: id")
            book = self.catalog.get_book(lang, book_id)
            lib_book = self.library.get_book(lang, book_id)
            if book is None:
                if lib_book is None:
                    self._error(404, "book not found")
                    return
                source_page = lib_book.get("source_page") or ""
                source_pdf = lib_book.get("source_pdf") or ""
                self._json(
                    {
                        "lang": lib_book.get("lang") or lang,
                        "book_id": lib_book.get("book_id") or book_id,
                        "title": lib_book.get("title") or "",
                        "author": lib_book.get("author") or "",
                        "fann": lib_book.get("fann") or "",
                        "maslak": lib_book.get("maslak") or "",
                        "century": lib_book.get("century"),
                        "source": lib_book.get("source") or "",
                        "source_page": source_page,
                        "source_pdf": source_pdf,
                        "url": source_page,
                        "pdf": source_pdf,
                        "reader": "",
                        "readable": True,
                        "library_only": True,
                        "copies": [],
                        "page_count": int(lib_book.get("page_count") or 0),
                        "content_source": lib_book.get("content_source") or "",
                    }
                )
                return
            if lib_book is not None:
                book["readable"] = True
                book["page_count"] = int(lib_book.get("page_count") or 0)
                book["content_source"] = lib_book.get("content_source") or ""
                book["own_copy"] = True
            else:
                book["readable"] = False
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
                offset = int(self._param(query, "offset", "0") or "0")
            except ValueError:
                raise ValueError("limit and offset must be integers")
            if offset < 0:
                raise ValueError("offset must be >= 0")
            limit = max(1, min(limit, 500))
            total = self.library.count()
            total_in_language = len(self.library.keys(lang)) if lang else total
            self._json(
                {
                    "total": total,
                    "total_in_language": total_in_language,
                    "limit": limit,
                    "offset": offset,
                    "books": [
                        {k: v for k, v in book.items() if k not in ("s3_prefix", "original_key")}
                        for book in self.library.list_books(lang, limit, offset)
                    ],
                }
            )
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

    def _handle_chat_post(self) -> None:
        body = self._read_json(64 * 1024)
        if not isinstance(body, dict):
            raise ValueError("JSON object required")
        message = str(body.get("message") or body.get("q") or "").strip()
        if not message:
            raise ValueError("message is required")
        if len(message) > 2000:
            raise ValueError("message must be at most 2000 characters")
        lang = str(body.get("lang") or self._cookie_lang() or "ur").lower()
        if lang not in SUPPORTED_LANGS:
            lang = "ur"
        history = body.get("history") if isinstance(body.get("history"), list) else []
        from maktaba.chat import handle_chat
        result = handle_chat(
            message, lang, self.catalog, self.library,
            history=history[-8:], base_url=self._base_url(),
        )
        self._json(result)

    def _handle_download(self, query: Dict[str, list]) -> None:
        lang = (self._param(query, "lang") or "").strip().lower()
        if lang not in SUPPORTED_LANGS:
            raise ValueError("lang must be ur, ar, en or hi")
        book_id = (self._param(query, "id") or self._param(query, "book_id") or "").strip()
        if not book_id:
            raise ValueError("id is required")
        book = self.library.get_book(lang, book_id)
        if not book:
            self._error(404, "book is not available in the archived library")
            return
        page_count = max(1, int(book.get("page_count") or 1))
        try:
            start = int(self._param(query, "from") or self._param(query, "page") or "1")
            end = int(self._param(query, "to") or str(page_count))
        except ValueError:
            raise ValueError("from and to must be integers")
        start = max(1, min(start, page_count))
        end = max(start, min(end, page_count))
        if end - start + 1 > 1000:
            raise ValueError("download range is limited to 1000 pages")
        fmt = (self._param(query, "format") or "txt").lower()
        if fmt not in ("txt", "md", "epub", "pdf", "searchable_pdf"):
            raise ValueError("format must be txt, md, epub, pdf or searchable_pdf")
        title = str(book.get("title") or book_id)
        author = str(book.get("author") or "")
        if fmt in ("pdf", "searchable_pdf"):
            if start != 1 or end != page_count:
                raise ValueError("PDF is available for the full book; use epub or txt for page ranges")
            if fmt == "pdf":
                s3_key = str(book.get("original_key") or "")
                if not s3_key:
                    raise ValueError("archived PDF is not available for this book")
            else:
                from maktaba import searchable as searchable_pdf
                s3_key = searchable_pdf.get_key(lang, book_id)
                if not s3_key:
                    raise ValueError("searchable PDF is not available yet for this book")
            bucket = os.environ.get("MAKTABA_BUCKET", "usmanghani-agentfs")
            try:
                proc = subprocess.run(
                    ["aws", "s3", "presign", f"s3://{bucket}/{s3_key}", "--expires-in", "300"],
                    capture_output=True, text=True, timeout=12,
                )
                location = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
                if proc.returncode != 0 or not location.startswith("http"):
                    raise RuntimeError(proc.stderr.strip()[:200] or "presign failed")
            except Exception as exc:
                raise RuntimeError(f"PDF download unavailable: {exc}")
            self.send_response(302)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        from maktaba import text as textlib
        pages = []
        for page_no in range(start, end + 1):
            obj = self.library.get_page(lang, book_id, page_no)
            if obj and obj.get("text"):
                cleaned = textlib.clean_page_text(str(obj.get("text") or ""), lang)
                if cleaned:
                    pages.append((page_no, cleaned))
        if fmt == "epub":
            from maktaba.ebook import build_epub
            body = build_epub(title, author, lang, pages, identifier=f"maktaba:{lang}:{book_id}:{start}-{end}")
            safe = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{lang}-{book_id}-{start}-{end}")[:120].strip("-") or "maktaba-download"
            self._send(200, body, "application/epub+zip", extra={
                "Content-Disposition": f'attachment; filename="{safe}.epub"',
                "X-Robots-Tag": "noindex, nofollow, noarchive",
            })
            return
        # txt / md
        page_texts = [p[1] for p in pages]
        if fmt == "md":
            header = f"# {title}\n\n"
            if author:
                header += f"*{author}*\n\n"
            header += f"Pages {start}–{end} of {page_count} · Al-Maktaba Library\n\n---\n\n"
        else:
            header = f"{title}\n"
            if author:
                header += f"{author}\n"
            header += f"Pages {start}-{end} of {page_count}\n\n"
        body = (header + "\n\n".join(page_texts)).encode("utf-8")
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", f"{lang}-{book_id}-{start}-{end}")[:120].strip("-") or "maktaba-download"
        filename = f"{safe}.{fmt}"
        content_type = "text/markdown; charset=utf-8" if fmt == "md" else "text/plain; charset=utf-8"
        self._send(200, body, content_type, extra={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Robots-Tag": "noindex, nofollow, noarchive",
        })

    def _handle_profile_post(self) -> None:
        data = self._read_json(max_bytes=64 * 1024)
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        profile = self._profile()
        if "gender" in data:
            gender = data["gender"]
            if not isinstance(gender, str) or gender.strip().lower() not in GENDERS:
                raise ValueError("gender must be 'male' or 'female'")
            profile["gender"] = gender.strip().lower()
        if "language" in data:
            language = data["language"]
            if not isinstance(language, str) or language.strip().lower() not in SUPPORTED_LANGS:
                raise ValueError("language must be one of: ur, ar, en, hi")
            profile["language"] = language.strip().lower()
        cookies = [
            f"maktaba_gender={profile['gender']}; Path=/; SameSite=Lax; Max-Age={PROFILE_MAX_AGE}",
            f"maktaba_lang={profile['language']}; Path=/; SameSite=Lax; Max-Age={PROFILE_MAX_AGE}",
        ]
        self._json(profile, extra={"Set-Cookie": cookies})

    def _handle_daily(self, query: Dict[str, list]) -> None:
        from maktaba import podcast, tts

        lang = (self._param(query, "lang") or self._cookie_lang() or "ur").strip().lower()
        if lang not in SUPPORTED_LANGS:
            raise ValueError(f"unsupported language: {lang}")
        gender = self._effective_gender(self._param(query, "gender"))
        # If today's generated episode has a snapshot, serve the exact same
        # excerpt so the displayed text always matches the narrated MP3 even
        # while the library continues ingesting new books.
        date_guess = _date.today().isoformat()
        audio_path = Path(
            podcast.episode_path(lang, gender, date_str=date_guess, base_dir=self.server.audio_dir)  # type: ignore[attr-defined]
        )
        meta_path = audio_path.with_suffix(".json")
        snapshot = None
        if meta_path.is_file():
            try:
                raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(raw_meta, dict) and raw_meta.get("book") and isinstance(raw_meta.get("text"), str):
                    snapshot = raw_meta
            except (OSError, ValueError):
                snapshot = None
        if snapshot is not None:
            reading = {
                "date": str(snapshot.get("date") or date_guess),
                "lang": lang,
                "book": snapshot.get("book"),
                "page": int(snapshot.get("page") or snapshot.get("page_start") or 0),
                "page_start": int(snapshot.get("page_start") or snapshot.get("page") or 0),
                "page_end": int(snapshot.get("page_end") or snapshot.get("page") or 0),
                "pages_read": int(snapshot.get("pages_read") or 0),
                "text": str(snapshot.get("text") or ""),
                "word_count": int(snapshot.get("word_count") or 0),
                "audiobook_excerpt": True,
                "attribution": snapshot.get("attribution") or "",
                "title": snapshot.get("title") or "",
            }
        else:
            reading = podcast.daily_reading(self.catalog, self.library, lang=lang)
            if not isinstance(reading, dict):
                raise RuntimeError("daily_reading returned an invalid result")
            date_str = str(reading.get("date") or date_guess)
            audio_path = Path(
                podcast.episode_path(lang, gender, date_str=date_str, base_dir=self.server.audio_dir)  # type: ignore[attr-defined]
            )
        date_str = str(reading.get("date") or date_guess)
        audio_url = f"/audio/daily/{lang}/{gender}/{date_str}.mp3" if audio_path.is_file() else None
        voice_info = tts.resolve_voice(lang, gender)
        payload: Dict[str, Any] = dict(reading)
        payload.update(
            {
                "date": date_str,
                "lang": lang,
                "gender": gender,
                "book": reading.get("book"),
                "page": reading.get("page"),
                "page_start": reading.get("page_start", reading.get("page")),
                "page_end": reading.get("page_end", reading.get("page")),
                "pages_read": reading.get("pages_read", 0),
                "word_count": reading.get("word_count", 0),
                "audiobook_excerpt": reading.get("audiobook_excerpt", True),
                "text": reading.get("text", ""),
                "attribution": reading.get("attribution", ""),
                "voice": voice_info,
                "voice_name": voice_info.get("voice") if isinstance(voice_info, dict) else voice_info,
                "audio_url": audio_url,
                "feed_url": f"/feed/{lang}/{gender}.xml",
            }
        )
        self._json(payload)

    def _handle_tts(self, query: Dict[str, list]) -> None:
        from maktaba import tts

        lang = (self._param(query, "lang") or self._cookie_lang() or "ur").strip().lower()
        if lang not in SUPPORTED_LANGS:
            raise ValueError(f"unsupported language: {lang}")
        gender = self._effective_gender(self._param(query, "gender"))
        text = self._param(query, "text")
        if text is None or text == "":
            from maktaba import text as textlib
            book_id = self._param(query, "book_id")
            if not book_id:
                raise ValueError("missing required parameter: text or book_id")
            try:
                page = int(self._param(query, "page", "1") or "1")
                pages = int(self._param(query, "pages", "1") or "1")
            except ValueError:
                raise ValueError("page and pages must be integers")
            pages = max(1, min(pages, 5))
            page_texts: List[str] = []
            started = False
            for offset in range(pages):
                data = self.library.get_page(lang, book_id, page + offset)
                if data is None:
                    if offset == 0:
                        self._error(404, "book is not available for online reading")
                        return
                    break
                raw_page = str(data.get("text") or "")
                cleaned_page = textlib.clean_page_text(raw_page, lang, for_speech=True)
                ok, _ = textlib.text_quality(cleaned_page, lang)
                if ok and cleaned_page:
                    started = True
                    page_texts.append(cleaned_page)
                elif started:
                    break
            if not page_texts:
                self._error(404, "no readable text available for speech on this page")
                return
            text = textlib.combine_pages(page_texts, lang) if len(page_texts) > 1 else page_texts[0]
            if len(text) > TTS_MAX_CHARS:
                cut = text[:TTS_MAX_CHARS]
                boundary = max(cut.rfind("۔"), cut.rfind("।"), cut.rfind("."), cut.rfind("؟"), cut.rfind("?"), cut.rfind("!"))
                text = cut[: boundary + 1] if boundary > TTS_MAX_CHARS * 0.5 else cut
        if len(text) > TTS_MAX_CHARS:
            raise ValueError(f"text must be at most {TTS_MAX_CHARS} characters")
        if not text.strip():
            raise ValueError("text is empty")
        voice = (tts.resolve_voice(lang, gender) or {}).get("voice")
        if not voice:
            raise RuntimeError("no voice available for requested language/gender")
        digest = hashlib.sha256((voice + text).encode("utf-8")).hexdigest()
        audio_dir = Path(self.server.audio_dir)  # type: ignore[attr-defined]
        cache_dir = audio_dir / "cache"
        cache_path = cache_dir / f"{digest}.mp3"
        if not cache_path.is_file():
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = cache_dir / f".{digest}.{os.getpid()}.{threading.get_ident()}.tmp.mp3"
            try:
                tts.synthesize(text, lang, gender, str(tmp_path))
                os.replace(tmp_path, cache_path)
                trim_cache(cache_dir, 1024)
            except Exception as exc:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
                if isinstance(exc, (ValueError, KeyError)):
                    raise
                raise RuntimeError(str(exc) or "speech synthesis failed")
        body = cache_path.read_bytes()
        self._send(200, body, "audio/mpeg", extra={"Cache-Control": "public, max-age=86400"})

    def _handle_tts_stream(self, query: Dict[str, list]) -> None:
        """Stream modern TTS audio chunks progressively (no full-file prebuild)."""
        from maktaba import speech
        lang = (self._param(query, "lang") or self._cookie_lang() or "ur").strip().lower()
        if lang not in SUPPORTED_LANGS:
            raise ValueError("lang must be ur, ar, en or hi")
        gender = self._effective_gender(self._param(query, "gender"))
        text = self._param(query, "text") or ""
        if not text.strip():
            book_id = self._param(query, "book_id")
            if not book_id:
                raise ValueError("missing required parameter: text or book_id")
            from maktaba import text as textlib
            try:
                page = int(self._param(query, "page", "1") or "1")
                pages = int(self._param(query, "pages", "1") or "1")
            except ValueError:
                raise ValueError("page and pages must be integers")
            pages = max(1, min(pages, 3))
            chunks: List[str] = []
            for offset in range(pages):
                data = self.library.get_page(lang, book_id, page + offset)
                if data is None:
                    if offset == 0:
                        self._error(404, "book is not available for online reading")
                        return
                    break
                cleaned = textlib.clean_page_text(str(data.get("text") or ""), lang, for_speech=True)
                ok, _ = textlib.text_quality(cleaned, lang)
                if ok and cleaned:
                    chunks.append(cleaned)
            if not chunks:
                self._error(404, "no readable text available for speech on this page")
                return
            text = textlib.combine_pages(chunks, lang) if len(chunks) > 1 else chunks[0]
        if len(text) > TTS_MAX_CHARS:
            raise ValueError(f"text must be at most {TTS_MAX_CHARS} characters")
        if not text.strip():
            raise ValueError("text is empty")
        self.send_response(200)
        self.send_header("Content-Type", speech.stream_mime(lang, gender))
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow, noarchive")
        self.end_headers()
        if self.command == "HEAD":
            return
        try:
            for chunk in speech.stream_speech(text, lang, gender):
                if not chunk:
                    continue
                self.wfile.write(f"{len(chunk):X}\r\n".encode("ascii") + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except Exception:
            self.close_connection = True

    def _handle_podcast_episodes(self, query: Dict[str, list]) -> None:
        from maktaba import podcast

        lang = (self._param(query, "lang") or self._cookie_lang() or "ur").strip().lower()
        if lang not in SUPPORTED_LANGS:
            raise ValueError(f"unsupported language: {lang}")
        gender = self._effective_gender(self._param(query, "gender"))
        episodes = podcast.list_episodes(lang, gender, base_dir=self.server.audio_dir)  # type: ignore[attr-defined]
        self._json({"lang": lang, "gender": gender, "episodes": episodes, "count": len(episodes)})

    def _handle_notebook_export(self, query: Dict[str, list]) -> None:
        fmt = (self._param(query, "format", "markdown") or "markdown").strip().lower()
        if fmt not in ("markdown", "json"):
            raise ValueError("format must be 'markdown' or 'json'")
        lang_param = self._param(query, "lang")
        lang = lang_param.strip().lower() if lang_param else None
        if lang is not None and lang not in SUPPORTED_LANGS:
            raise ValueError(f"unsupported language: {lang}")
        book_id = self._param(query, "book_id") or None
        q = (self._param(query, "q") or "").strip()
        try:
            limit = int(self._param(query, "limit", "50") or "50")
        except ValueError:
            raise ValueError("limit must be an integer")
        if limit < 1:
            raise ValueError("limit must be >= 1")
        limit = min(limit, 200)
        scanned = exported = 0

        def build_bundle(book: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            nonlocal scanned, exported
            b_lang = str(book.get("lang") or "")
            b_id = str(book.get("book_id") or "")
            page_count = int(book.get("page_count") or 0)
            needle = q.casefold()
            meta_match = bool(needle) and (
                needle in str(book.get("title") or "").casefold()
                or needle in str(book.get("author") or "").casefold()
            )
            pages: List[Dict[str, Any]] = []
            for page_no in range(1, min(page_count, 500) + 1):
                if scanned >= MAX_EXPORT_SCAN or exported >= MAX_EXPORT_PAGES:
                    break
                scanned += 1
                data = self.library.get_page(b_lang, b_id, page_no)
                text = (data or {}).get("text") or ""
                if needle and not meta_match and needle not in text.casefold():
                    continue
                exported += 1
                pages.append({"page": page_no, "text": text})
            if needle and not meta_match and not pages and not book_id:
                return None
            return {
                "lang": b_lang,
                "book_id": b_id,
                "title": book.get("title") or "",
                "author": book.get("author") or "",
                "fann": book.get("fann") or "",
                "source": book.get("source") or "",
                "page_count": page_count,
                "pages": pages,
            }

        bundles: List[Dict[str, Any]] = []
        if book_id:
            langs = [lang] if lang else list(SUPPORTED_LANGS)
            found = None
            for candidate_lang in langs:
                found = self.library.get_book(candidate_lang, book_id)
                if found is not None:
                    break
            if found is None:
                self._error(404, "book not found")
                return
            bundle = build_bundle(found)
            if bundle is not None:
                bundles.append(bundle)
        else:
            candidates = self.library.list_books(lang, 500 if q else limit)
            for book in candidates:
                if len(bundles) >= limit or scanned >= MAX_EXPORT_SCAN or exported >= MAX_EXPORT_PAGES:
                    break
                bundle = build_bundle(book)
                if bundle is not None:
                    bundles.append(bundle)

        total_pages = sum(len(b["pages"]) for b in bundles)
        if fmt == "json":
            payload = {
                "lang": lang,
                "book_id": book_id,
                "q": q,
                "total_books": len(bundles),
                "total_pages": total_pages,
                "books": bundles,
            }
            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            self._send(
                200,
                body,
                "application/json; charset=utf-8",
                extra={"Content-Disposition": 'attachment; filename="maktaba-notebook.json"'},
            )
            return

        lines: List[str] = ["# Al-Maktaba Notebook Export", ""]
        if lang:
            lines.append(f"- Language: {lang}")
        if book_id:
            lines.append(f"- Book: {book_id}")
        if q:
            lines.append(f"- Query: {q}")
        lines.append(f"- Books: {len(bundles)}")
        lines.append(f"- Pages: {total_pages}")
        lines.append("")
        for bundle in bundles:
            title = bundle["title"] or bundle["book_id"]
            lines.append(f"## {title}")
            lines.append("")
            if bundle["author"]:
                lines.append(f"- Author: {bundle['author']}")
            lines.append(f"- Language: {bundle['lang']}")
            lines.append(f"- Book ID: {bundle['book_id']}")
            if bundle["fann"]:
                lines.append(f"- Category: {bundle['fann']}")
            if bundle["source"]:
                lines.append(f"- Source: {bundle['source']}")
            lines.append(f"- Pages: {len(bundle['pages'])}")
            lines.append("")
            for page in bundle["pages"]:
                lines.append(f"### Page {page['page']}")
                lines.append("")
                lines.append(page["text"])
                lines.append("")
        body = ("\n".join(lines).rstrip() + "\n").encode("utf-8")
        self._send(
            200,
            body,
            "text/markdown; charset=utf-8",
            extra={"Content-Disposition": 'attachment; filename="maktaba-notebook.md"'},
        )

    def _handle_mcp_discover(self) -> None:
        tools: List[str] = []
        try:
            mcp_server = importlib.import_module("mcp.server")
        except ImportError:
            mcp_server = None
        if mcp_server is not None:
            for item in getattr(mcp_server, "TOOLS", []) or []:
                if isinstance(item, dict):
                    name = item.get("name")
                    if name:
                        tools.append(str(name))
                elif isinstance(item, str):
                    tools.append(item)
        self._json(
            {
                "name": "al-maktaba-catalog",
                "endpoint": self._base_url() + "/mcp",
                "transport": "streamable-http",
                "tools": tools,
            }
        )

    def _handle_mcp_post(self) -> None:
        try:
            payload = self._read_json(max_bytes=2 * 1024 * 1024)
        except ValueError as exc:
            self._json(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}},
                status=400,
            )
            return
        try:
            mcp_server = importlib.import_module("mcp.server")
            handle_rpc = getattr(mcp_server, "handle_rpc")
        except (ImportError, AttributeError) as exc:
            self._error(500, f"MCP server unavailable: {exc}")
            return

        def dispatch(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            return handle_rpc(item, catalog=self.catalog, library=self.library, search=self.search)

        if isinstance(payload, list):
            if len(payload) > MAX_RPC_BATCH:
                raise ValueError(f"a batch may contain at most {MAX_RPC_BATCH} calls")
            results = []
            for item in payload:
                if not isinstance(item, dict):
                    continue
                result = dispatch(item)
                if result is not None:
                    results.append(result)
            if not results:
                self._send(202, b"", "application/json; charset=utf-8")
                return
            self._json(results)
            return
        if not isinstance(payload, dict):
            self._json(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}},
                status=400,
            )
            return
        result = dispatch(payload)
        if result is None:
            self._send(202, b"", "application/json; charset=utf-8")
            return
        self._json(result)

    # -- static files ------------------------------------------------------
    def _serve_static(self, path: str) -> None:
        if path == "/robots.txt":
            body = (
                "User-agent: *\n"
                "Allow: /$\n"
                "Allow: /static/\n"
                "Allow: /manifest.webmanifest\n"
                "Allow: /sw.js\n"
                "Allow: /offline.html\n"
                "Allow: /static/icon.svg\n"
                "Allow: /api/books\n"
                "Allow: /api/book\n"
                "Allow: /api/authors\n"
                "Allow: /api/author\n"
                "Allow: /api/languages\n"
                "Allow: /api/filters\n"
                "Allow: /api/stats\n"
                "Allow: /api/daily\n"
                "Allow: /api/mcp/discover\n"
                "Allow: /feed/\n"
                "Allow: /share/\n"
                "Allow: /openapi.json\n"
                "Allow: /.well-known/\n"
                "Allow: /llms.txt\n"
                "Disallow: /api/reader\n"
                "Disallow: /api/reader/search\n"
                "Disallow: /api/page-image\n"
                "Disallow: /api/library/search\n"
                "Disallow: /api/library\n"
                "Disallow: /api/tts\n"
                "Disallow: /api/profile\n"
                "Disallow: /api/podcast/episodes\n"
                "Disallow: /api/notebook/export\n"
                "Disallow: /api/sessions\n"
                "Disallow: /api/auth/\n"
                "Disallow: /api/me\n"
                "Disallow: /api/tokens\n"
                "Disallow: /api/public/\n"
                "Disallow: /read\n"
                "Disallow: /api/artifacts/\n"
                "Disallow: /a2a\n"
                "Disallow: /mcp\n"
                "# Reader pages and multi-page audiobook narration use our archived copies.\n"
                "# Notebook exports are user-initiated for NotebookLM import, not for crawlers.\n"
                "# Daily audiobook RSS feeds are public at /feed/<lang>/<male|female>.xml; live TTS is interactive only.\n"
            )
            self._send(200, body.encode("utf-8"), "text/plain; charset=utf-8")
            return
        if path == "/llms.txt":
            body = (
                "# Al-Maktaba Catalog\n"
                "> Searchable catalog of Islamic books with an interactive reader backed by our own archived copies in private S3.\n\n"
                "Catalog metadata is public: GET /api/books, /api/book, /api/author, /api/authors, /api/stats, /api/languages, /api/filters.\n"
                "Reading uses our archived copies: GET /api/book returns readable/own_copy/page_count; the interactive reader "
                "is at /read?lang=<ur|ar|en|hi>&id=<book_id>&page=<n> and shows the original page scans with typeset text. "
                "Typography uses local Naskh (Amiri) for Arabic, Nastaleeq (Jameel Noori) for Urdu, and Noto Sans Devanagari for Hindi.\n"
                "Mobile/PWA: installable app at / with manifest at /manifest.webmanifest, service worker /sw.js, offline page /offline.html.\n"
                "Daily audiobook and podcast: GET /api/daily returns a continuous multi-page excerpt (no page numbers or running headers); "
                "GET /api/podcast/episodes lists full audiobook-style daily MP3 excerpts; interactive /api/tts narrates continuous "
                "multi-page chunks for the reader; RSS feeds at /feed/<lang>/<male|female>.xml. User profile gender (POST /api/profile) "
                "enforces male voices for male profiles and female voices for female profiles across TTS/podcast endpoints.\n"
                "Chat-first assistant: sign in at / (Google OIDC or configured admin login), build per-user collections in "
                "agent sessions, generate EPUB/PDF/audio/video artifacts, and share collections publicly at /share/<slug>. "
                "Per-user assistant API: /api/auth/me, /auth/google/login, /api/sessions, /api/sessions/<id>/messages, "
                "/api/tokens (bearer tokens shown once; revoke anytime), /api/artifacts/<id>/content, /api/public/sessions/<slug>.\n"
                "Podcast subscriptions: public RSS feeds at /feed/<ur|ar|en|hi>/<male|female>.xml include all past and newly generated daily episodes.\n"
                "AI integrations: OpenAPI 3.1 at /openapi.json, ChatGPT plugin manifest at /.well-known/ai-plugin.json, "
                "MCP manifest at /.well-known/mcp.json, discovery at /api/mcp/discover, and MCP JSON-RPC 2.0 over HTTP at POST /mcp "
                "(tools: search_books, get_book, get_stats, list_filters, list_authors, get_author, search_library, get_library_book, "
                "get_library_page, get_daily_reading, list_podcast_episodes, export_notebook).\n"
                "NotebookLM import: user-initiated text bundles at /api/notebook/export?format=markdown|json&lang=&book_id=&limit=.\n"
                "Not allowed for automated bulk indexing: /api/reader, /api/reader/search, /api/library/search, /api/library, "
                "/api/page-image, /api/tts, /api/notebook/export, /api/podcast/episodes, /mcp; these require interactive or authorized use.\n"
                "License/provenance: metadata derives from Al-Maktaba al-Basiqa (upstream) and our daily vendored harvest; "
                "archived/downloaded books remain the authors'/publishers' property. Please attribute and respect source terms.\n"
            )
            self._send(200, body.encode("utf-8"), "text/plain; charset=utf-8")
            return
        if path == "/openapi.json":
            self._serve_plugin_file("chatgpt/openapi.json")
            return
        if path == "/.well-known/ai-plugin.json":
            self._serve_plugin_file("chatgpt/ai-plugin.json")
            return
        if path == "/.well-known/mcp.json":
            self._serve_plugin_file("mcp.json")
            return
        if path.startswith("/feed/"):
            self._serve_feed(path)
            return
        if path.startswith("/audio/"):
            self._serve_audio(path)
            return

        extra: Optional[Dict[str, Any]] = None
        page = {"/": "assistant.html", "/assistant": "assistant.html", "/read": "reader.html",
                "/ocr": "ocr.html", "/ocr/": "ocr.html",
                "/classic": "index.html", "/index.html": "index.html", "/offline.html": "offline.html"}.get(path)
        if page:
            self.send_html(page)
            return
        if path == "/favicon.ico":
            file_path = STATIC_DIR / "icon.svg"
        elif path == "/manifest.webmanifest":
            file_path = STATIC_DIR / "manifest.webmanifest"
        elif path == "/sw.js":
            file_path = STATIC_DIR / "sw.js"
            extra = {"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"}
        elif path.startswith("/icons/"):
            name = path[len("/icons/"):]
            if not name or "/" in name or "\\" in name or name.startswith("."):
                self._error(404, "not found")
                return
            file_path = STATIC_DIR / "icons" / name
            if not file_path.is_file():
                file_path = STATIC_DIR / name
        elif path.startswith("/static/"):
            name = unquote(path[len("/static/"):])
            parts = name.split("/") if name else []
            if not parts or any(part in ("", ".", "..") or part.startswith(".") or "\\" in part for part in parts):
                self._error(404, "not found")
                return
            static_root = STATIC_DIR.resolve()
            file_path = static_root.joinpath(*parts).resolve()
            if file_path != static_root and static_root not in file_path.parents:
                self._error(404, "not found")
                return
            if "v=" in urlsplit(self.path).query:
                extra = {"Cache-Control": "public, max-age=31536000, immutable"}
            elif file_path.suffix in (".woff2", ".ttf"):
                extra = {"Cache-Control": "public, max-age=2592000"}
        else:
            self._error(404, "not found")
            return
        if not file_path.is_file():
            self._error(404, "not found")
            return
        body = file_path.read_bytes()
        ctype = CONTENT_TYPES.get(file_path.suffix.lower()) or mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
        self._send(200, body, ctype, extra=extra)

    def _serve_plugin_file(self, rel_path: str) -> None:
        file_path = PLUGINS_DIR / rel_path
        if not file_path.is_file():
            self._error(404, "not found")
            return
        text = file_path.read_text(encoding="utf-8")
        body = text.replace("__BASE_URL__", self._base_url()).encode("utf-8")
        self._send(200, body, "application/json; charset=utf-8")

    def _serve_feed(self, path: str) -> None:
        match = re.fullmatch(r"/feed/([A-Za-z0-9_-]+)/([A-Za-z]+)\.xml", path)
        if not match:
            self._error(404, "feed not found")
            return
        lang = match.group(1).lower()
        gender = match.group(2).lower()
        if lang not in SUPPORTED_LANGS:
            self._error(404, "unknown language")
            return
        if gender not in GENDERS:
            self._error(404, "unknown gender")
            return
        from maktaba import podcast

        xml = podcast.render_rss(
            lang,
            gender,
            base_dir=self.server.audio_dir,  # type: ignore[attr-defined]
            base_url=self._base_url(),
        )
        body = xml.encode("utf-8") if isinstance(xml, str) else xml
        self._send(200, body, "application/rss+xml; charset=utf-8")

    def _serve_audio(self, path: str) -> None:
        raw = unquote(path[len("/audio/"):])
        if not raw or "\x00" in raw or "\\" in raw or raw.startswith("/"):
            self._error(404, "not found")
            return
        parts = raw.split("/")
        if any(part in ("", ".", "..") for part in parts):
            self._error(404, "not found")
            return
        root = Path(self.server.audio_dir).resolve()  # type: ignore[attr-defined]
        candidate = root.joinpath(*parts).resolve()
        # Episode sidecar files hold server paths; only the audio itself is published.
        if root not in candidate.parents or candidate.suffix.lower() != ".mp3" or not candidate.is_file():
            self._error(404, "not found")
            return
        size = candidate.stat().st_size
        ctype = "audio/mpeg"
        base_headers: Dict[str, Any] = {
            "Accept-Ranges": "bytes",
            "Cache-Control": "public, max-age=3600",
        }
        range_header = self.headers.get("Range")
        if range_header:
            parsed = parse_byte_range(range_header, size)
            if parsed is None:
                self._begin_response(
                    416, ctype, 0, extra={**base_headers, "Content-Range": f"bytes */{size}"}
                )
                return
            start, end = parsed
            status = 206
            length = end - start + 1
            extra = {**base_headers, "Content-Range": f"bytes {start}-{end}/{size}"}
        else:
            start, end = 0, size - 1
            status = 200
            length = size
            extra = base_headers
        self._begin_response(status, ctype, length, extra=extra)
        if self.command == "HEAD" or length == 0:
            return
        with candidate.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)


def create_server(
    db_path: str,
    host: str = "127.0.0.1",
    port: int = 8080,
    quiet: bool = False,
    library_db: Optional[str] = None,
    search_client: Optional[Any] = None,
    audio_dir: Optional[str] = None,
    users_db: Optional[str] = None,
    artifacts_root: Optional[str] = None,
) -> ThreadingHTTPServer:
    lib_path = library_db if library_db is not None else os.environ.get("MAKTABA_LIBRARY_DB", "/data/maktaba/library.sqlite")
    if (os.environ.get("MAKTABA_BACKEND") or "sqlite").strip().lower() == "mysql":
        from maktaba.mysql_store import MySQLCatalog, MySQLLibrary, settings_from_env
        settings = settings_from_env()
        catalog = MySQLCatalog(settings)
        library_obj: Any = MySQLLibrary(settings)
        index_db = os.environ.get("MAKTABA_SEARCH_INDEX") or str(Path(lib_path).with_name("search.sqlite"))
        search = search_client if search_client is not None else LibrarySearch(index_db=index_db, library=library_obj)
    else:
        catalog = Catalog(db_path)
        library_obj = Library(lib_path)
        search = search_client if search_client is not None else LibrarySearch(lib_path)
    audio_path = audio_dir if audio_dir is not None else os.environ.get("MAKTABA_AUDIO_DIR", DEFAULT_AUDIO_DIR)
    server = ThreadingHTTPServer((host, port), CatalogHandler)
    server.daemon_threads = True
    server.catalog = catalog  # type: ignore[attr-defined]
    server.library = library_obj  # type: ignore[attr-defined]
    server.search = search  # type: ignore[attr-defined]
    server.audio_dir = str(audio_path)  # type: ignore[attr-defined]
    server.quiet = quiet  # type: ignore[attr-defined]
    server.limiter = RateLimiter()  # type: ignore[attr-defined]
    if users_db is not None:
        users_path = users_db
    elif os.environ.get("MAKTABA_USERS_DB"):
        users_path = os.environ["MAKTABA_USERS_DB"]
    else:
        users_path = str(Path(lib_path).resolve().parent / "users.sqlite")
    if artifacts_root is None:
        artifacts_root = str(Path(lib_path).resolve().parent / "user-artifacts")
    server.accounts = AccountStore(users_path)  # type: ignore[attr-defined]
    server.documents = Documents(  # type: ignore[attr-defined]
        server.library, os.environ.get("MAKTABA_DOCUMENTS_DB") or str(Path(users_path).resolve().parent / "documents.sqlite"))
    server.assistant = AssistantService(  # type: ignore[attr-defined]
        server.accounts, catalog, server.library, server.documents, search, artifacts_root=artifacts_root)
    return server


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", default=os.environ.get("MAKTABA_DB", "catalog.sqlite"), help="path to catalog.sqlite")
    parser.add_argument("--library-db", default=os.environ.get("MAKTABA_LIBRARY_DB", "/data/maktaba/library.sqlite"), help="path to library.sqlite")
    parser.add_argument("--audio-dir", default=os.environ.get("MAKTABA_AUDIO_DIR", DEFAULT_AUDIO_DIR), help="directory for podcast audio and TTS cache")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("MAKTABA_PORT", "8080")), help="port (default 8080)")
    parser.add_argument("--quiet", action="store_true", help="disable request logging")
    args = parser.parse_args(argv)
    try:
        server = create_server(args.db, args.host, args.port, quiet=args.quiet, library_db=args.library_db, audio_dir=args.audio_dir)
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
