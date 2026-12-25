"""Integration tests for the chat-first assistant backend: auth, collections, artifacts, MCP/A2A."""

import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.server import create_server  # noqa: E402
from tests.test_backend_features import FakeSearch, write_catalog_fixture, write_library_fixture  # noqa: E402


class AssistantApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = mock.patch.dict(os.environ, {
            "MAKTABA_DEV_LOGIN": "1",
            "MAKTABA_AUTH_USER": "admin",
            "MAKTABA_AUTH_PASSWORD": "test-admin-password",
            "OPENROUTER_API_KEY": "",
            "MAKTABA_LLM_KEY_FILE": "/nonexistent-key-file",
            "MAKTABA_GOOGLE_CLIENT_ID": "",
            "MAKTABA_GOOGLE_CLIENT_SECRET": "",
        })
        cls.env.start()
        cls.tmp = Path(tempfile.mkdtemp(prefix="maktaba-assistant-"))
        cls.db_path = cls.tmp / "catalog.sqlite"
        write_catalog_fixture(cls.db_path)
        cls.library_db = cls.tmp / "library.sqlite"
        write_library_fixture(cls.library_db)
        cls.server = create_server(
            str(cls.db_path), host="127.0.0.1", port=0, quiet=True,
            library_db=str(cls.library_db), search_client=FakeSearch(),
            audio_dir=str(cls.tmp / "audio"), users_db=str(cls.tmp / "users.sqlite"),
            artifacts_root=str(cls.tmp / "artifacts"),
        )
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.env.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        hdrs = dict(headers or {})
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        try:
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def login(self, email="a@example.com", name="Alice"):
        status, headers, data = self.request("POST", "/api/auth/dev-login", {"email": email, "name": name})
        self.assertEqual(status, 200)
        payload = json.loads(data.decode())
        cookie = (headers.get("Set-Cookie") or "").split(";", 1)[0]
        return cookie, payload["api_token_once"], payload["user"]

    def test_public_gate_and_google_start(self):
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"assistant-v3.js", body)
        status, _, data = self.request("GET", "/api/sessions")
        self.assertEqual(status, 401)
        status, _, data = self.request("GET", "/api/auth/me")
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(data.decode())["authenticated"])
        with mock.patch.dict(os.environ, {
            "MAKTABA_GOOGLE_CLIENT_ID": "cid.test.apps.googleusercontent.com",
            "MAKTABA_GOOGLE_CLIENT_SECRET": "secret-test",
            "MAKTABA_PUBLIC_BASE_URL": "https://catalog.example.test",
        }):
            from maktaba import auth
            info = auth.start_login("https://ignored", "/")
            self.assertIn("accounts.google.com", info["url"])
            self.assertIn("code_challenge=", info["url"])
            self.assertIn("nonce=", info["url"])
            self.assertEqual(info["redirect_uri"], "https://catalog.example.test/auth/google/callback")
            status, headers, _ = self.request("GET", "/auth/google/login")
            self.assertEqual(status, 302)
            self.assertIn("accounts.google.com", headers.get("Location", ""))

    def test_sessions_collection_chat_and_ownership(self):
        cookie, token, user = self.login()
        auth = {"Cookie": cookie}
        status, _, data = self.request("GET", "/api/auth/me", headers=auth)
        me = json.loads(data.decode())
        self.assertTrue(me["authenticated"])
        self.assertEqual(me["user"]["email"], "a@example.com")
        status, _, data = self.request("POST", "/api/sessions", {"title": "My tests", "language": "en"}, headers=auth)
        self.assertEqual(status, 201)
        sid = json.loads(data.decode())["session"]["id"]
        # Fallback chat (LLM key disabled): list/help.
        status, _, data = self.request("POST", f"/api/sessions/{sid}/messages", {"message": "help"}, headers=auth)
        self.assertEqual(status, 200)
        result = json.loads(data.decode())
        self.assertEqual(result["model"], "fallback")
        self.assertIn("curate", result["reply"].lower())
        # Add/update/delete item via API.
        status, _, data = self.request("POST", f"/api/sessions/{sid}/items", {
            "kind": "note", "lang": "en", "title": "Note 1", "text": "Patience is beautiful.",
        }, headers=auth)
        self.assertEqual(status, 200)
        item_id = json.loads(data.decode())["item"]["id"]
        status, _, data = self.request("PATCH", f"/api/sessions/{sid}/items/{item_id}", {"note": "curated"}, headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data.decode())["item"]["note"], "curated")
        # Artifact generation (EPUB) via fallback chat.
        status, _, data = self.request("POST", f"/api/sessions/{sid}/messages", {"message": "make an epub of my collection"}, headers=auth)
        self.assertEqual(status, 200)
        result = json.loads(data.decode())
        artifacts = result["session"]["artifacts"]
        self.assertTrue(any(a["kind"] == "epub" for a in artifacts))
        art = next(a for a in artifacts if a["kind"] == "epub")
        status, headers, body = self.request("GET", art["url"], headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "application/epub+zip")
        self.assertTrue(body.startswith(b"PK"))
        # Sharing makes public session and artifact readable without auth.
        status, _, data = self.request("PATCH", f"/api/sessions/{sid}", {"is_public": True}, headers=auth)
        self.assertEqual(status, 200)
        sess = json.loads(data.decode())["session"]
        self.assertTrue(sess["is_public"])
        self.assertTrue(sess["public_url"].startswith("/share/"))
        slug = sess["public_url"].rsplit("/", 1)[-1]
        status, _, data = self.request("GET", f"/api/public/sessions/{slug}")
        self.assertEqual(status, 200)
        public_session = json.loads(data.decode())["session"]
        self.assertEqual(public_session["title"], "My tests")
        for pub_art in public_session["artifacts"]:
            self.assertNotIn("file_path", pub_art)
            self.assertEqual(pub_art["url"], f"/api/public/artifacts/{pub_art['id']}/content")
        status, headers, body = self.request("GET", f"/api/public/artifacts/{art['id']}/content")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"PK"))
        # Second user cannot see or mutate first user's session/artifact.
        cookie2, token2, _ = self.login("b@example.com", "Bob")
        auth2 = {"Cookie": cookie2}
        status, _, _ = self.request("GET", f"/api/sessions/{sid}", headers=auth2)
        self.assertEqual(status, 404)
        status, _, _ = self.request("GET", art["url"], headers=auth2)
        self.assertEqual(status, 404)
        status, _, _ = self.request("DELETE", f"/api/sessions/{sid}/items/{item_id}", headers=auth2)
        self.assertEqual(status, 404)
        # Tokens rotate/list/revoke.
        status, _, data = self.request("POST", "/api/tokens", {"label": "test"}, headers=auth)
        self.assertEqual(status, 200)
        tok = json.loads(data.decode())
        self.assertTrue(tok["token"].startswith("mkt_"))
        status, _, data = self.request("GET", "/api/tokens", headers=auth)
        self.assertGreaterEqual(len(json.loads(data.decode())["tokens"]), 2)
        status, _, _ = self.request("DELETE", f"/api/tokens/{tok['token_info']['id']}", headers=auth)
        self.assertEqual(status, 200)
        # Delete session.
        status, _, _ = self.request("DELETE", f"/api/sessions/{sid}", headers=auth)
        self.assertEqual(status, 200)
        status, _, _ = self.request("GET", f"/api/sessions/{sid}", headers=auth)
        self.assertEqual(status, 404)

    def test_basic_login_and_cross_origin_rejection(self):
        # Basic admin login works when MAKTABA_AUTH_PASSWORD is set.
        status, headers, data = self.request("POST", "/api/auth/basic-login", {
            "username": "admin", "password": "test-admin-password",
        })
        self.assertEqual(status, 200)
        cookie = (headers.get("Set-Cookie") or "").split(";", 1)[0]
        self.assertIn("maktaba_session=", cookie)
        status, _, _ = self.request("POST", "/api/auth/basic-login", {"username": "admin", "password": "wrong"})
        self.assertEqual(status, 401)
        # Cross-origin browser mutation with mismatched Origin is rejected.
        status, _, _ = self.request("POST", "/api/sessions", {"title": "x"}, headers={
            "Cookie": cookie, "Origin": "https://evil.example",
        })
        self.assertEqual(status, 403)
        # Disabled dev-login returns 404 when env flag is not enabled.
        with mock.patch.dict(os.environ, {"MAKTABA_DEV_LOGIN": "0"}):
            status, _, _ = self.request("POST", "/api/auth/dev-login", {"email": "x@y.z"})
            self.assertEqual(status, 404)

    def test_mcp_and_a2a_bearer(self):
        cookie, token, user = self.login("mcp@example.com", "MCP User")
        auth = {"Cookie": cookie}
        status, _, data = self.request("POST", "/api/sessions", {"title": "MCP collection", "language": "en"}, headers=auth)
        sid = json.loads(data.decode())["session"]["id"]
        bearer = {"Authorization": f"Bearer {token}", "MCP-Protocol-Version": "2026-07-28"}
        status, _, data = self.request("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=bearer)
        self.assertEqual(status, 200)
        tools = json.loads(data.decode())["result"]["tools"]
        self.assertIn("add_note", [t["name"] for t in tools])
        status, _, data = self.request("POST", "/mcp", {
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "add_note", "arguments": {"session_id": sid, "title": "MCP note", "text": "From MCP"}},
        }, headers=bearer)
        self.assertEqual(status, 200)
        result = json.loads(data.decode())["result"]
        self.assertFalse(result["isError"])
        # Invalid bearer is rejected.
        status, _, _ = self.request("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                    headers={"Authorization": "Bearer invalid"})
        self.assertEqual(status, 401)
        # A2A card + SendMessage.
        status, _, data = self.request("GET", "/.well-known/agent-card.json")
        self.assertEqual(status, 200)
        card = json.loads(data.decode())
        self.assertIn("/a2a", card["url"])
        status, _, data = self.request("POST", "/a2a", {
            "jsonrpc": "2.0", "id": 3, "method": "SendMessage",
            "params": {"message": {"role": "user", "messageId": "m1", "parts": [{"kind": "text", "text": "show my collection"}]}},
        }, headers={"Authorization": f"Bearer {token}", "A2A-Version": "1.0"})
        self.assertEqual(status, 200)
        payload = json.loads(data.decode())
        self.assertIn("result", payload)
        task = payload["result"]["task"]
        self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")
        self.assertTrue(task.get("artifacts"))
        status, _, _ = self.request("POST", "/a2a", {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {}},
                                    headers={"Cookie": cookie})
        self.assertEqual(status, 401)

    def test_llm_tool_loop(self):
        cookie, _, _ = self.login("llm@example.com", "LLM User")
        auth = {"Cookie": cookie}
        status, _, data = self.request("POST", "/api/sessions", {"title": "LLM", "language": "en"}, headers=auth)
        sid = json.loads(data.decode())["session"]["id"]
        responses = [
            {"content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "add_note", "arguments": json.dumps({"title": "LLM note", "text": "Added by model"})}}], "model": "fake"},
            {"content": "Added the note to your collection.", "tool_calls": [], "model": "fake"},
        ]
        with mock.patch("maktaba.llm.chat_completion", side_effect=responses):
            status, _, data = self.request("POST", f"/api/sessions/{sid}/messages", {"message": "Add a note"}, headers=auth)
        self.assertEqual(status, 200)
        res = json.loads(data.decode())
        self.assertEqual(res["model"], "llm")
        self.assertIn("Added the note", res["reply"])
        self.assertTrue(any(i["title"] == "LLM note" for i in res["session"]["items"]))
        self.assertTrue(any(e["tool"] == "add_note" and e["ok"] for e in res["tool_events"]))


if __name__ == "__main__":
    unittest.main()
