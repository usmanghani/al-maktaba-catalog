"""SQLite store for users, auth sessions, API tokens, agent sessions, collections and artifacts.

All per-user data lives in a separate writable database (default
/data/maktaba/users.sqlite).  The catalog/library databases remain read-only.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

DEFAULT_USERS_DB = os.environ.get("MAKTABA_USERS_DB", "/data/maktaba/users.sqlite")
SUPPORTED_LANGS = ("ur", "ar", "en", "hi")
GENDERS = ("male", "female")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    google_sub TEXT UNIQUE,
    email TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    picture TEXT NOT NULL DEFAULT '',
    locale TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT 'ur',
    gender TEXT NOT NULL DEFAULT 'male',
    created_at REAL NOT NULL,
    last_login_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS oauth_states (
    state TEXT PRIMARY KEY,
    nonce TEXT NOT NULL,
    code_verifier TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    next_path TEXT NOT NULL DEFAULT '/',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS api_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    prefix TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    last_used_at REAL,
    revoked_at REAL,
    FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS agent_sessions (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT 'New collection',
    summary TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT 'ur',
    gender TEXT,
    is_public INTEGER NOT NULL DEFAULT 0,
    share_slug TEXT UNIQUE,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    deleted_at REAL,
    FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tool_events TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    FOREIGN KEY(session_id) REFERENCES agent_sessions(id)
);
CREATE TABLE IF NOT EXISTS collection_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'book',
    lang TEXT NOT NULL DEFAULT 'ur',
    book_id TEXT,
    title TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    page_start INTEGER,
    page_end INTEGER,
    note TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    meta TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    FOREIGN KEY(session_id) REFERENCES agent_sessions(id)
);
CREATE TABLE IF NOT EXISTS artifacts (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    mime TEXT NOT NULL DEFAULT 'application/octet-stream',
    filename TEXT NOT NULL DEFAULT '',
    file_path TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    meta TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    FOREIGN KEY(session_id) REFERENCES agent_sessions(id)
);
CREATE TABLE IF NOT EXISTS a2a_tasks (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    session_id TEXT,
    context_id TEXT,
    state TEXT NOT NULL DEFAULT 'completed',
    message TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_items_session ON collection_items(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_artifacts_session ON artifacts(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_agent_sessions_user ON agent_sessions(user_id, deleted_at, updated_at);
CREATE INDEX IF NOT EXISTS idx_api_tokens_user ON api_tokens(user_id, revoked_at);
CREATE TABLE IF NOT EXISTS turn_feedback (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    user_message_id INTEGER,
    assistant_message_id INTEGER,
    question TEXT NOT NULL DEFAULT '',
    answer TEXT NOT NULL DEFAULT '',
    rating TEXT NOT NULL DEFAULT '',
    comment TEXT NOT NULL DEFAULT '',
    suggested_answer TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'new',
    include_in_training INTEGER NOT NULL DEFAULT 1,
    source_url TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_feedback_user ON turn_feedback(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_feedback_session ON turn_feedback(session_id, assistant_message_id);
CREATE INDEX IF NOT EXISTS idx_feedback_status ON turn_feedback(status, include_in_training);
"""


def _now() -> float:
    return time.time()


def _hash_secret(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _json_load(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


MAX_SESSIONS_PER_USER = 500
MAX_ITEMS_PER_SESSION = 500
_ITEM_TEXT_LIMITS = {"note": 4000, "text": 20000}


class AccountStore:
    """Thread-safe-enough SQLite store using short-lived WAL connections."""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = str(db_path or DEFAULT_USERS_DB)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()
        for suffix in ("", "-wal", "-shm"):
            if os.path.exists(self.db_path + suffix):
                os.chmod(self.db_path + suffix, 0o600)

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=15.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=15000")
        con.execute("PRAGMA foreign_keys=ON")
        return con

    def init_schema(self) -> None:
        with self._connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)
            if any(r["name"] == "bootstrap_token" for r in con.execute("PRAGMA table_info(auth_sessions)")):
                # Earlier builds parked a plaintext API token here until first page load.
                con.execute("ALTER TABLE auth_sessions DROP COLUMN bootstrap_token")

    # ---- OAuth state -----------------------------------------------------
    def create_oauth_state(self, state: str, nonce: str, code_verifier: str, redirect_uri: str, next_path: str) -> None:
        with self._connect() as con:
            con.execute(
                "INSERT OR REPLACE INTO oauth_states (state, nonce, code_verifier, redirect_uri, next_path, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (state, nonce, code_verifier, redirect_uri, next_path, _now()),
            )
            con.execute("DELETE FROM oauth_states WHERE created_at < ?", (_now() - 900,))

    def consume_oauth_state(self, state: str) -> Optional[Dict[str, Any]]:
        with self._connect() as con:
            row = con.execute("SELECT * FROM oauth_states WHERE state = ?", (state,)).fetchone()
            if row is None:
                return None
            con.execute("DELETE FROM oauth_states WHERE state = ?", (state,))
            if float(row["created_at"]) < _now() - 900:
                return None
            return dict(row)

    # ---- users -----------------------------------------------------------
    def upsert_google_user(
        self,
        google_sub: str,
        email: str,
        name: str = "",
        picture: str = "",
        locale: str = "",
        language: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = _now()
        with self._connect() as con:
            row = con.execute("SELECT * FROM users WHERE google_sub = ?", (google_sub,)).fetchone()
            if row is None:
                lang = language if language in SUPPORTED_LANGS else ("en" if (locale or "").startswith("en") else "ur")
                cur = con.execute(
                    "INSERT INTO users (google_sub, email, name, picture, locale, language, created_at, last_login_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (google_sub, email, name, picture, locale, lang, now, now),
                )
                user_id = int(cur.lastrowid)
            else:
                user_id = int(row["id"])
                con.execute(
                    # A name the user chose in Settings outlives later sign-ins.
                    "UPDATE users SET email=?, name=COALESCE(NULLIF(name, ''), ?), picture=COALESCE(NULLIF(?, ''), picture), "
                    "locale=COALESCE(NULLIF(?, ''), locale), last_login_at=? WHERE id=?",
                    (email, name, picture, locale, now, user_id),
                )
        return self.get_user(user_id)  # type: ignore[return-value]

    def get_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as con:
            row = con.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
            return dict(row) if row else None

    def update_user(self, user_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        allowed = {"name": str, "language": str, "gender": str, "picture": str}
        updates: List[str] = []
        params: List[Any] = []
        for key, value in fields.items():
            if key not in allowed or value is None:
                continue
            if key == "language" and value not in SUPPORTED_LANGS:
                raise ValueError("language must be ur, ar, en or hi")
            if key == "gender" and value not in GENDERS:
                raise ValueError("gender must be male or female")
            updates.append(f"{key} = ?")
            params.append(allowed[key](value).strip()[:120 if key == "name" else 500])
        if not updates:
            return self.get_user(user_id)
        params.append(int(user_id))
        with self._connect() as con:
            con.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", params)
        return self.get_user(user_id)

    # ---- auth sessions ---------------------------------------------------
    def create_auth_session(self, user_id: int, days: int = 30) -> str:
        raw = secrets.token_urlsafe(32)
        now = _now()
        with self._connect() as con:
            con.execute(
                "INSERT INTO auth_sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (_hash_secret(raw), int(user_id), now, now + days * 86400),
            )
            con.execute("DELETE FROM auth_sessions WHERE expires_at < ?", (now,))
        return raw

    def get_user_by_auth_session(self, raw: str) -> Optional[Dict[str, Any]]:
        if not raw:
            return None
        with self._connect() as con:
            row = con.execute(
                "SELECT u.* FROM auth_sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = ? AND s.expires_at > ?",
                (_hash_secret(raw), _now()),
            ).fetchone()
            return dict(row) if row else None

    def delete_auth_session(self, raw: str) -> None:
        if not raw:
            return
        with self._connect() as con:
            con.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (_hash_secret(raw),))

    # ---- API tokens ------------------------------------------------------
    def create_api_token(self, user_id: int, label: str = "Google login") -> Dict[str, Any]:
        raw = "mkt_" + secrets.token_urlsafe(32)
        prefix = raw[:12]
        now = _now()
        with self._connect() as con:
            cur = con.execute(
                "INSERT INTO api_tokens (user_id, token_hash, prefix, label, created_at) VALUES (?, ?, ?, ?, ?)",
                (int(user_id), _hash_secret(raw), prefix, label[:80], now),
            )
            token_id = int(cur.lastrowid)
        return {
            "id": token_id,
            "prefix": prefix,
            "label": label[:80],
            "created_at": now,
            "last_used_at": None,
            "revoked_at": None,
            "token": raw,
        }

    def list_api_tokens(self, user_id: int) -> List[Dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT id, prefix, label, created_at, last_used_at, revoked_at FROM api_tokens "
                "WHERE user_id = ? ORDER BY created_at DESC", (int(user_id),)
            ).fetchall()
            return [dict(r) for r in rows]

    def revoke_api_token(self, user_id: int, token_id: int) -> bool:
        with self._connect() as con:
            cur = con.execute(
                "UPDATE api_tokens SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
                (_now(), int(token_id), int(user_id)),
            )
            return cur.rowcount > 0

    def get_user_by_api_token(self, raw: str) -> Optional[Dict[str, Any]]:
        if not raw:
            return None
        now = _now()
        with self._connect() as con:
            row = con.execute(
                "SELECT t.id AS token_id, t.prefix, u.* FROM api_tokens t JOIN users u ON u.id = t.user_id "
                "WHERE t.token_hash = ? AND t.revoked_at IS NULL",
                (_hash_secret(raw),),
            ).fetchone()
            if row is None:
                return None
            data = dict(row)
            con.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (now, data["token_id"]))
            return {k: data[k] for k in ("id", "google_sub", "email", "name", "picture", "locale", "language", "gender", "created_at", "last_login_at")}

    # ---- agent sessions / collections -----------------------------------
    def _session_row(self, row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        data["is_public"] = bool(data.get("is_public"))
        for key in ("created_at", "updated_at"):
            data[key] = float(data.get(key) or 0.0)
        return data

    def list_sessions(self, user_id: int) -> List[Dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT s.*, "
                "(SELECT COUNT(*) FROM collection_items i WHERE i.session_id=s.id) AS item_count, "
                "(SELECT COUNT(*) FROM artifacts a WHERE a.session_id=s.id) AS artifact_count, "
                "(SELECT MAX(created_at) FROM messages m WHERE m.session_id=s.id) AS last_message_at "
                "FROM agent_sessions s WHERE s.user_id = ? AND s.deleted_at IS NULL "
                "ORDER BY s.updated_at DESC LIMIT 500",
                (int(user_id),),
            ).fetchall()
            return [self._session_row(r) for r in rows]

    def _check_session_quota(self, user_id: int) -> None:
        with self._connect() as con:
            count = con.execute(
                "SELECT COUNT(*) FROM agent_sessions WHERE user_id=? AND deleted_at IS NULL", (int(user_id),)).fetchone()[0]
        if count >= MAX_SESSIONS_PER_USER:
            raise ValueError("You have reached the limit for collections. Delete one you no longer need.")

    def create_session(self, user_id: int, title: str = "", language: str = "ur", gender: Optional[str] = None) -> Dict[str, Any]:
        self._check_session_quota(user_id)
        sid = "ses_" + uuid.uuid4().hex
        now = _now()
        lang = language if language in SUPPORTED_LANGS else "ur"
        gen = gender if gender in GENDERS else None
        title = (title or "New collection").strip()[:160] or "New collection"
        with self._connect() as con:
            con.execute(
                "INSERT INTO agent_sessions (id, user_id, title, summary, language, gender, created_at, updated_at) "
                "VALUES (?, ?, ?, '', ?, ?, ?, ?)",
                (sid, int(user_id), title, lang, gen, now, now),
            )
        return self.get_session(sid, user_id)  # type: ignore[return-value]

    def get_session(self, session_id: str, user_id: int, include_deleted: bool = False) -> Optional[Dict[str, Any]]:
        with self._connect() as con:
            row = con.execute(
                "SELECT s.*, "
                "(SELECT COUNT(*) FROM collection_items i WHERE i.session_id=s.id) AS item_count, "
                "(SELECT COUNT(*) FROM artifacts a WHERE a.session_id=s.id) AS artifact_count, "
                "(SELECT MAX(created_at) FROM messages m WHERE m.session_id=s.id) AS last_message_at "
                "FROM agent_sessions s WHERE s.id = ? AND s.user_id = ?"
                + ("" if include_deleted else " AND s.deleted_at IS NULL"),
                (session_id, int(user_id)),
            ).fetchone()
            return self._session_row(row) if row else None

    def update_session(self, session_id: str, user_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        allowed = {"title": str, "summary": str, "language": str, "gender": str, "is_public": int}
        updates: List[str] = []
        params: List[Any] = []
        for key, value in fields.items():
            if key not in allowed or value is None:
                continue
            if key == "language":
                if value not in SUPPORTED_LANGS:
                    raise ValueError("language must be ur, ar, en or hi")
            elif key == "gender":
                if value not in GENDERS:
                    raise ValueError("gender must be male or female")
            elif key == "is_public":
                value = 1 if bool(value) else 0
            else:
                value = str(value).strip()[:160 if key == "title" else 2000]
            updates.append(f"{key} = ?")
            params.append(value)
        if not updates:
            return self.get_session(session_id, user_id)
        updates.append("updated_at = ?")
        params.append(_now())
        params.extend([session_id, int(user_id)])
        with self._connect() as con:
            con.execute(
                f"UPDATE agent_sessions SET {', '.join(updates)} WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
                params,
            )
        return self.get_session(session_id, user_id)

    def set_session_public(self, session_id: str, user_id: int, public: bool) -> Optional[Dict[str, Any]]:
        with self._connect() as con:
            row = con.execute(
                "SELECT share_slug FROM agent_sessions WHERE id=? AND user_id=? AND deleted_at IS NULL",
                (session_id, int(user_id)),
            ).fetchone()
            if row is None:
                return None
            # Turning sharing off retires the link for good; sharing again makes a new one.
            slug = (row["share_slug"] or secrets.token_urlsafe(12)) if public else None
            con.execute(
                "UPDATE agent_sessions SET is_public=?, share_slug=?, updated_at=? WHERE id=? AND user_id=?",
                (1 if public else 0, slug, _now(), session_id, int(user_id)),
            )
        return self.get_session(session_id, user_id)

    def copy_session(self, session_id: str, user_id: int) -> Dict[str, Any]:
        """Copy a collection's title, summary and items into another account."""
        self._check_session_quota(user_id)
        now = _now()
        new_id = "ses_" + uuid.uuid4().hex
        with self._connect() as con:
            con.execute(
                "INSERT INTO agent_sessions (id, user_id, title, summary, language, gender, created_at, updated_at) "
                "SELECT ?, ?, title, summary, language, NULL, ?, ? FROM agent_sessions WHERE id=?",
                (new_id, int(user_id), now, now, session_id),
            )
            con.execute(
                "INSERT INTO collection_items (session_id, user_id, kind, lang, book_id, title, author, page_start, page_end, note, text, meta, created_at, updated_at) "
                "SELECT ?, ?, kind, lang, book_id, title, author, page_start, page_end, note, text, meta, ?, ? "
                "FROM collection_items WHERE session_id=? ORDER BY id",
                (new_id, int(user_id), now, now, session_id),
            )
        return self.get_session(new_id, user_id)  # type: ignore[return-value]

    def delete_session(self, session_id: str, user_id: int) -> bool:
        """Remove a collection with its chat, items and generated files."""
        if self.get_session(session_id, user_id) is None:
            return False
        with self._connect() as con:
            files = [r[0] for r in con.execute("SELECT file_path FROM artifacts WHERE session_id=?", (session_id,))]
            for table in ("messages", "collection_items", "artifacts", "a2a_tasks"):
                con.execute(f"DELETE FROM {table} WHERE session_id=?", (session_id,))
            con.execute("DELETE FROM agent_sessions WHERE id=? AND user_id=?", (session_id, int(user_id)))
        for path in files:
            try:
                os.unlink(path)
            except OSError:
                pass
        return True

    def get_public_session(self, slug: str) -> Optional[Dict[str, Any]]:
        if not slug:
            return None
        with self._connect() as con:
            row = con.execute(
                "SELECT s.*, u.name AS owner_name, u.picture AS owner_picture "
                "FROM agent_sessions s JOIN users u ON u.id = s.user_id "
                "WHERE s.share_slug = ? AND s.is_public = 1 AND s.deleted_at IS NULL",
                (slug,),
            ).fetchone()
            if row is None:
                return None
            data = self._session_row(row)
            data["owner_name"] = row["owner_name"] or "Al-Maktaba user"
            data["owner_picture"] = row["owner_picture"] or ""
            return data

    # ---- messages --------------------------------------------------------
    def add_message(self, session_id: str, user_id: int, role: str, content: str, tool_events: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        now = _now()
        events = json.dumps(tool_events or [], ensure_ascii=False)
        with self._connect() as con:
            cur = con.execute(
                "INSERT INTO messages (session_id, user_id, role, content, tool_events, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, int(user_id), role, content, events, now),
            )
            con.execute("UPDATE agent_sessions SET updated_at=? WHERE id=? AND user_id=?", (now, session_id, int(user_id)))
            return {"id": int(cur.lastrowid), "session_id": session_id, "role": role, "content": content,
                    "tool_events": tool_events or [], "created_at": now}

    def count_user_messages(self, user_id: int, since: float) -> int:
        with self._connect() as con:
            return con.execute(
                "SELECT COUNT(*) FROM messages WHERE user_id=? AND role='user' AND created_at>?", (int(user_id), since)
            ).fetchone()[0]

    def list_messages(self, session_id: str, user_id: int, limit: int = 200) -> List[Dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM messages WHERE session_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, int(user_id), max(1, min(int(limit), 1000))),
            ).fetchall()
            out = []
            for row in reversed(rows):
                item = dict(row)
                item["tool_events"] = _json_load(item.get("tool_events"), [])
                item["created_at"] = float(item.get("created_at") or 0.0)
                out.append(item)
            return out

    # ---- collection items ------------------------------------------------
    def _item_row(self, row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        data["meta"] = _json_load(data.get("meta"), {})
        data["created_at"] = float(data.get("created_at") or 0.0)
        data["updated_at"] = float(data.get("updated_at") or 0.0)
        return data

    def add_item(self, session_id: str, user_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        if self.get_session(session_id, user_id) is None:
            return None
        kind = str(fields.get("kind") or "book").strip().lower()
        if kind not in ("book", "excerpt", "note"):
            raise ValueError("kind must be book, excerpt or note")
        lang = str(fields.get("lang") or "ur")
        if lang not in SUPPORTED_LANGS:
            raise ValueError("lang must be ur, ar, en or hi")
        page_start = fields.get("page_start")
        page_end = fields.get("page_end")
        try:
            page_start = int(page_start) if page_start not in (None, "") else None
            page_end = int(page_end) if page_end not in (None, "") else page_start
        except (TypeError, ValueError):
            raise ValueError("page_start/page_end must be integers")
        if page_start is not None:
            page_start = max(1, page_start)
            page_end = max(page_start, page_end or page_start)
        now = _now()
        meta = fields.get("meta") if isinstance(fields.get("meta"), dict) else {}
        with self._connect() as con:
            count = con.execute("SELECT COUNT(*) FROM collection_items WHERE session_id=?", (session_id,)).fetchone()[0]
            if count >= MAX_ITEMS_PER_SESSION:
                raise ValueError(f"A collection can hold at most {MAX_ITEMS_PER_SESSION} items.")
            cur = con.execute(
                "INSERT INTO collection_items (session_id, user_id, kind, lang, book_id, title, author, page_start, page_end, note, text, meta, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, int(user_id), kind, lang,
                 (str(fields.get("book_id")).strip()[:300] if fields.get("book_id") else None),
                 str(fields.get("title") or "")[:300],
                 str(fields.get("author") or "")[:300],
                 page_start, page_end,
                 str(fields.get("note") or "")[:4000],
                 str(fields.get("text") or "")[:20000],
                 json.dumps(meta, ensure_ascii=False), now, now),
            )
            item_id = int(cur.lastrowid)
            con.execute("UPDATE agent_sessions SET updated_at=? WHERE id=?", (now, session_id))
        return self.get_item(session_id, user_id, item_id)

    def get_item(self, session_id: str, user_id: int, item_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM collection_items WHERE id=? AND session_id=? AND user_id=?",
                (int(item_id), session_id, int(user_id)),
            ).fetchone()
            return self._item_row(row) if row else None

    def list_items(self, session_id: str, user_id: int) -> List[Dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM collection_items WHERE session_id=? AND user_id=? ORDER BY id ASC",
                (session_id, int(user_id)),
            ).fetchall()
            return [self._item_row(r) for r in rows]

    def update_item(self, session_id: str, user_id: int, item_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        allowed = {"title": str, "author": str, "note": str, "text": str, "page_start": int, "page_end": int, "kind": str}
        updates: List[str] = []
        params: List[Any] = []
        for key, value in fields.items():
            if key not in allowed or value is None:
                continue
            if key == "kind" and value not in ("book", "excerpt", "note"):
                raise ValueError("kind must be book, excerpt or note")
            updates.append(f"{key} = ?")
            params.append(value if allowed[key] is int else str(value)[:_ITEM_TEXT_LIMITS.get(key, 300)])
        if not updates:
            return self.get_item(session_id, user_id, item_id)
        updates.append("updated_at = ?")
        params.append(_now())
        params.extend([int(item_id), session_id, int(user_id)])
        with self._connect() as con:
            con.execute(
                f"UPDATE collection_items SET {', '.join(updates)} WHERE id=? AND session_id=? AND user_id=?",
                params,
            )
        return self.get_item(session_id, user_id, item_id)

    def delete_item(self, session_id: str, user_id: int, item_id: int) -> bool:
        with self._connect() as con:
            cur = con.execute(
                "DELETE FROM collection_items WHERE id=? AND session_id=? AND user_id=?",
                (int(item_id), session_id, int(user_id)),
            )
            if cur.rowcount:
                con.execute("UPDATE agent_sessions SET updated_at=? WHERE id=?", (_now(), session_id))
            return cur.rowcount > 0

    # ---- artifacts -------------------------------------------------------
    def _artifact_row(self, row: sqlite3.Row) -> Dict[str, Any]:
        data = dict(row)
        data["meta"] = _json_load(data.get("meta"), {})
        data["created_at"] = float(data.get("created_at") or 0.0)
        data["url"] = f"/api/artifacts/{data['id']}/content"
        return data

    def add_artifact(
        self,
        session_id: str,
        user_id: int,
        kind: str,
        title: str,
        mime: str,
        filename: str,
        file_path: str,
        size: int = 0,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        if self.get_session(session_id, user_id) is None:
            return None
        aid = "art_" + uuid.uuid4().hex
        now = _now()
        with self._connect() as con:
            con.execute(
                "INSERT INTO artifacts (id, session_id, user_id, kind, title, mime, filename, file_path, size, meta, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (aid, session_id, int(user_id), kind[:32], title[:300], mime[:120], filename[:240], str(file_path), int(size),
                 json.dumps(meta or {}, ensure_ascii=False), now),
            )
            con.execute("UPDATE agent_sessions SET updated_at=? WHERE id=?", (now, session_id))
        return self.get_artifact(aid, user_id)

    def get_artifact(self, artifact_id: str, user_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as con:
            row = con.execute("SELECT * FROM artifacts WHERE id=? AND user_id=?", (artifact_id, int(user_id))).fetchone()
            return self._artifact_row(row) if row else None

    def get_artifact_public(self, slug: str, artifact_id: str) -> Optional[Dict[str, Any]]:
        """Artifact of a collection that is shared under ``slug`` right now."""
        with self._connect() as con:
            row = con.execute(
                "SELECT a.* FROM artifacts a JOIN agent_sessions s ON s.id = a.session_id "
                "WHERE a.id=? AND s.share_slug=? AND s.is_public=1 AND s.deleted_at IS NULL",
                (artifact_id, slug),
            ).fetchone()
            return self._artifact_row(row) if row else None

    def artifact_bytes(self, user_id: int) -> int:
        with self._connect() as con:
            return int(con.execute("SELECT COALESCE(SUM(size), 0) FROM artifacts WHERE user_id=?", (int(user_id),)).fetchone()[0])

    def list_artifacts(self, session_id: str, user_id: int) -> List[Dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM artifacts WHERE session_id=? AND user_id=? ORDER BY created_at DESC",
                (session_id, int(user_id)),
            ).fetchall()
            return [self._artifact_row(r) for r in rows]

    # ---- A2A tasks -------------------------------------------------------
    def a2a_create_task(self, user_id: int, text: str, context: Dict[str, Any], result: Dict[str, Any], artifacts: Optional[List[Any]] = None) -> Dict[str, Any]:
        tid = "task_" + uuid.uuid4().hex
        now = _now()
        payload = {"reply": result.get("reply", ""), "session_id": result.get("session_id"), "artifacts": artifacts or result.get("artifacts") or [], "tool_events": result.get("tool_events") or []}
        with self._connect() as con:
            con.execute(
                "INSERT INTO a2a_tasks (id, user_id, session_id, context_id, state, message, result_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'completed', ?, ?, ?, ?)",
                (tid, int(user_id), result.get("session_id"), context.get("context_id") or context.get("contextId"), text, json.dumps(payload, ensure_ascii=False), now, now),
            )
        return self.a2a_get_task(tid, user_id)  # type: ignore[return-value]

    def a2a_get_task(self, task_id: str, user_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as con:
            row = con.execute("SELECT * FROM a2a_tasks WHERE id=? AND user_id=?", (task_id, int(user_id))).fetchone()
            if row is None:
                return None
            data = dict(row)
            data["result"] = _json_load(data.get("result_json"), {})
            data["created_at"] = float(data.get("created_at") or 0.0)
            data["updated_at"] = float(data.get("updated_at") or 0.0)
            return data

    def a2a_cancel_task(self, task_id: str, user_id: int) -> Optional[Dict[str, Any]]:
        task = self.a2a_get_task(task_id, user_id)
        if task is None:
            return None
        if task["state"] in ("working", "submitted"):
            with self._connect() as con:
                con.execute("UPDATE a2a_tasks SET state='canceled', updated_at=? WHERE id=? AND user_id=?", (_now(), task_id, int(user_id)))
        return self.a2a_get_task(task_id, user_id)

    # ---- turn feedback / continuous improvement --------------------------
    @staticmethod
    def _feedback_row(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["include_in_training"] = bool(d.get("include_in_training", 1))
        d["created_at"] = float(d.get("created_at") or 0.0)
        d["updated_at"] = float(d.get("updated_at") or 0.0)
        return d

    @staticmethod
    def is_admin_user(user: Optional[Dict[str, Any]]) -> bool:
        if not user:
            return False
        emails = {
            e.strip().lower()
            for e in (os.environ.get("MAKTABA_ADMIN_EMAILS") or os.environ.get("MAKTABA_ADMIN_EMAIL") or "").split(",")
            if e.strip()
        }
        return bool(emails and str(user.get("email") or "").strip().lower() in emails)

    def get_accessible_session(self, session_id: str, user_id: int) -> Optional[Dict[str, Any]]:
        """Return session if owned by user_id or publicly shared."""
        with self._connect() as con:
            row = con.execute(
                "SELECT id, user_id, title, language, is_public, share_slug FROM agent_sessions "
                "WHERE id=? AND deleted_at IS NULL AND (user_id=? OR is_public=1)",
                (session_id, int(user_id)),
            ).fetchone()
            return dict(row) if row else None

    def upsert_feedback(
        self,
        user_id: int,
        question: str,
        answer: str = "",
        *,
        session_id: str = "",
        user_message_id: Optional[int] = None,
        assistant_message_id: Optional[int] = None,
        rating: str = "",
        comment: str = "",
        suggested_answer: str = "",
        status: str = "new",
        include_in_training: bool = True,
        source_url: str = "",
        model: str = "",
        feedback_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        now = _now()
        rating = rating if rating in ("up", "down", "good", "bad") else ""
        status = status if status in ("new", "approved", "archived") else "new"
        fields = (
            str(session_id or "")[:120],
            int(user_message_id) if user_message_id is not None else None,
            int(assistant_message_id) if assistant_message_id is not None else None,
            str(question or "")[:8000],
            str(answer or "")[:20000],
            rating,
            str(comment or "")[:8000],
            str(suggested_answer or "")[:20000],
            status,
            1 if include_in_training else 0,
            str(source_url or "")[:500],
            str(model or "")[:120],
            now,
        )
        with self._connect() as con:
            row = None
            if feedback_id:
                row = con.execute("SELECT * FROM turn_feedback WHERE id=? AND user_id=?", (str(feedback_id), int(user_id))).fetchone()
            elif assistant_message_id is not None:
                row = con.execute(
                    "SELECT * FROM turn_feedback WHERE user_id=? AND assistant_message_id=? ORDER BY updated_at DESC LIMIT 1",
                    (int(user_id), int(assistant_message_id)),
                ).fetchone()
            if row is not None:
                fid = row["id"]
                # Preserve admin approval unless explicitly passed.
                next_status = row["status"] if status == "new" and row["status"] in ("approved", "archived") else status
                vals = list(fields)
                vals[8] = next_status
                for idx, col in ((0, "session_id"), (1, "user_message_id"), (2, "assistant_message_id"),
                                 (3, "question"), (4, "answer"), (5, "rating"), (6, "comment"), (7, "suggested_answer")):
                    if vals[idx] in ("", None):
                        vals[idx] = row[col]
                vals.append(fid)
                con.execute(
                    "UPDATE turn_feedback SET session_id=?, user_message_id=?, assistant_message_id=?, question=?, answer=?, "
                    "rating=?, comment=?, suggested_answer=?, status=?, include_in_training=?, source_url=?, model=?, updated_at=? WHERE id=?",
                    tuple(vals),
                )
            else:
                fid = uuid.uuid4().hex[:24]
                con.execute(
                    "INSERT INTO turn_feedback (id, user_id, session_id, user_message_id, assistant_message_id, question, answer, "
                    "rating, comment, suggested_answer, status, include_in_training, source_url, model, updated_at, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (fid, int(user_id)) + fields[:-1] + (now, now),
                )
            out = con.execute("SELECT * FROM turn_feedback WHERE id=?", (fid,)).fetchone()
            return self._feedback_row(out)

    def list_feedback(
        self,
        user_id: int,
        *,
        status: Optional[str] = None,
        rating: Optional[str] = None,
        session_id: Optional[str] = None,
        include_all: bool = False,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if not include_all:
            clauses.append("user_id=?")
            params.append(int(user_id))
        if status in ("new", "approved", "archived"):
            clauses.append("status=?")
            params.append(status)
        if rating in ("up", "down", "good", "bad"):
            clauses.append("rating=?")
            params.append(rating)
        if session_id:
            clauses.append("session_id=?")
            params.append(str(session_id))
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(int(limit), 1000)))
        with self._connect() as con:
            rows = con.execute(
                f"SELECT * FROM turn_feedback {where} ORDER BY updated_at DESC LIMIT ?", tuple(params)
            ).fetchall()
            return [self._feedback_row(r) for r in rows]

    def update_feedback(self, feedback_id: str, user_id: int, patch: Dict[str, Any], allow_admin: bool = False) -> Optional[Dict[str, Any]]:
        cols: List[str] = []
        vals: List[Any] = []
        mapping = {
            "question": ("question", str, 8000),
            "answer": ("answer", str, 20000),
            "comment": ("comment", str, 8000),
            "suggested_answer": ("suggested_answer", str, 20000),
            "session_id": ("session_id", str, 120),
            "source_url": ("source_url", str, 500),
        }
        for key, (col, typ, limit) in mapping.items():
            if key in patch:
                cols.append(f"{col}=?")
                vals.append(str(patch[key] or "")[:limit])
        if "rating" in patch:
            r = str(patch.get("rating") or "")
            if r not in ("", "up", "down", "good", "bad"):
                raise ValueError("rating must be up, down, or empty")
            cols.append("rating=?")
            vals.append(r)
        if "include_in_training" in patch:
            cols.append("include_in_training=?")
            vals.append(1 if patch["include_in_training"] else 0)
        if allow_admin and "status" in patch:
            st = str(patch.get("status") or "")
            if st not in ("new", "approved", "archived"):
                raise ValueError("status must be new, approved or archived")
            cols.append("status=?")
            vals.append(st)
        if not cols:
            with self._connect() as con:
                row = con.execute("SELECT * FROM turn_feedback WHERE id=? AND user_id=?", (feedback_id, int(user_id))).fetchone()
            return self._feedback_row(row) if row else None
        cols.append("updated_at=?")
        vals.extend([_now(), feedback_id, int(user_id)])
        with self._connect() as con:
            cur = con.execute(f"UPDATE turn_feedback SET {', '.join(cols)} WHERE id=? AND user_id=?", tuple(vals))
            if cur.rowcount == 0:
                return None
            row = con.execute("SELECT * FROM turn_feedback WHERE id=?", (feedback_id,)).fetchone()
            return self._feedback_row(row)

    def delete_feedback(self, feedback_id: str, user_id: int, allow_admin: bool = False) -> bool:
        with self._connect() as con:
            if allow_admin:
                cur = con.execute("DELETE FROM turn_feedback WHERE id=?", (feedback_id,))
            else:
                cur = con.execute("DELETE FROM turn_feedback WHERE id=? AND user_id=?", (feedback_id, int(user_id)))
            return cur.rowcount > 0

    def feedback_examples_for(self, user_id: int, query_text: str, limit: int = 2) -> List[Dict[str, Any]]:
        """Return relevant preferred-answer examples for this user (own + admin-approved)."""
        import re as _re
        tokens = set(t.lower() for t in _re.findall(r"[\w؀-ۿ]{3,}", query_text or ""))
        if not tokens:
            return []
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM turn_feedback WHERE include_in_training=1 AND length(suggested_answer) > 0 "
                "AND (status='approved' OR user_id=?) ORDER BY updated_at DESC LIMIT 300",
                (int(user_id),),
            ).fetchall()
        scored = []
        for r in rows:
            qtoks = set(t.lower() for t in _re.findall(r"[\w؀-ۿ]{3,}", r["question"] or ""))
            overlap = len(tokens & qtoks)
            if overlap > 0:
                scored.append((overlap + (0.5 if r["status"] == "approved" else 0.0), r))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [self._feedback_row(r) for _, r in scored[:max(1, min(int(limit), 5))]]
