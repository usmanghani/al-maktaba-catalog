"""Integration tests for the chat-first assistant backend: auth, collections, artifacts, MCP/A2A."""

import http.client
import json
import os
import re
import shutil
import socket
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


def model_reply(text="", calls=()):
    return {"content": text, "finish_reason": "stop", "tool_calls": [
        {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        for i, (name, args) in enumerate(calls)]}


class AssistantApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = mock.patch.dict(os.environ, {
            "MAKTABA_DEV_LOGIN": "1",
            "MAKTABA_AUTH_USER": "admin",
            "MAKTABA_AUTH_PASSWORD": "test-admin-password",
            "OPENROUTER_API_KEY": "",
            "MAKTABA_LLM_KEY_FILE": "/nonexistent-key-file",
            "MAKTABA_BUCKET": "",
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
        status, _, data = self.request("POST", "/api/tokens", {"label": "test"}, headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        return cookie, json.loads(data)["token"], payload["user"]

    def new_session(self, cookie, title="Test"):
        status, _, data = self.request("POST", "/api/sessions", {"title": title, "language": "ur"}, headers={"Cookie": cookie})
        self.assertEqual(status, 201)
        return json.loads(data)["session"]["id"]

    def add_book(self, cookie, sid, **fields):
        body = {"kind": "book", "lang": "ur", "book_id": "namaz-ki-ahmiyat", "title": "نماز کی اہمیت", **fields}
        status, _, data = self.request("POST", f"/api/sessions/{sid}/items", body, headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        return json.loads(data)["item"]["id"]

    def test_public_gate_and_google_start(self):
        status, _, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertRegex(body.decode(), r"/static/assistant\.js\?v=[0-9a-f]{12}")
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
            info = auth.start_login("https://ignored")
            self.assertIn("accounts.google.com", info["url"])
            self.assertIn("code_challenge=", info["url"])
            self.assertIn("nonce=", info["url"])
            self.assertEqual(info["redirect_uri"], "https://catalog.example.test/auth/google/callback")
            # Login starts on the public host, where the finishing cookie will be valid.
            status, headers, _ = self.request("GET", "/auth/google/login?next=/read%3Fid%3D1")
            self.assertEqual(headers["Location"], "https://catalog.example.test/auth/google/login?next=%2Fread%3Fid%3D1")
            status, headers, _ = self.request("GET", "/auth/google/login", headers={"Host": "catalog.example.test"})
            self.assertEqual(status, 302)
            self.assertIn("accounts.google.com", headers["Location"])
            state = headers["Set-Cookie"].split("=", 1)[1].split(";", 1)[0]
            self.assertIn("HttpOnly", headers["Set-Cookie"])
            # A callback from a browser that did not start the login is refused and leaves the state unused.
            with mock.patch("maktaba.auth.finish_login") as finish:
                for cookie in ({}, {"Cookie": "maktaba_oauth=other"}):
                    status, headers, _ = self.request("GET", f"/auth/google/callback?state={state}&code=x", headers=cookie)
                    self.assertEqual(headers["Location"], "/?auth_error=expired")
                finish.assert_not_called()
                finish.return_value = {"google_sub": "g1", "email": "g@example.com", "name": "G", "picture": "", "locale": ""}
                status, headers, _ = self.request("GET", f"/auth/google/callback?state={state}&code=x",
                                                  headers={"Cookie": f"maktaba_oauth={state}"})
                self.assertEqual((status, headers["Location"]), (302, "/"))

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
        # Without a language model the reply says so instead of pretending.
        status, _, data = self.request("POST", f"/api/sessions/{sid}/messages", {"message": "help"}, headers=auth)
        self.assertEqual(status, 200)
        self.assertIn("Nothing in your collection changed", json.loads(data)["reply"])
        # Add/update/delete item via API.
        status, _, data = self.request("POST", f"/api/sessions/{sid}/items", {
            "kind": "note", "lang": "en", "title": "Note 1", "text": "Patience is beautiful.",
        }, headers=auth)
        self.assertEqual(status, 200)
        item_id = json.loads(data.decode())["item"]["id"]
        status, _, data = self.request("PATCH", f"/api/sessions/{sid}/items/{item_id}", {"note": "curated"}, headers=auth)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data.decode())["item"]["note"], "curated")
        with mock.patch("maktaba.llm.stream_chat", side_effect=[
            model_reply(calls=[("generate_epub", {})]), model_reply("Your EPUB is ready."),
        ]):
            status, _, data = self.request("POST", f"/api/sessions/{sid}/messages", {"message": "make an epub"}, headers=auth)
        self.assertEqual(status, 200)
        artifacts = json.loads(data)["session"]["artifacts"]
        self.assertNotIn("file_path", artifacts[0])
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
            self.assertEqual(pub_art["url"], f"/api/public/sessions/{slug}/artifacts/{pub_art['id']}/content")
        status, headers, body = self.request("GET", f"/api/public/sessions/{slug}/artifacts/{art['id']}/content")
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

    def stream(self, cookie, sid, message):
        status, headers, data = self.request("POST", f"/api/sessions/{sid}/messages", {"message": message},
                                             headers={"Cookie": cookie, "Accept": "text/event-stream"})
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/event-stream"))
        return [json.loads(line[6:]) for line in data.decode().split("\n\n") if line.startswith("data: ")]

    def test_streamed_turn_reports_each_step(self):
        cookie, _, _ = self.login("stream@example.com")
        sid = self.new_session(cookie)

        def turns(messages, *, on_reasoning, on_text, **_):
            if messages[-1]["role"] == "user":
                on_reasoning("I should add it.")
                return model_reply(calls=[("add_book", {"lang": "ur", "book_id": "namaz-ki-ahmiyat"}), ("add_book", {"book_id": "nope"})])
            on_text("Added ")
            on_text("it.")
            return model_reply("Added it.")

        with mock.patch("maktaba.llm.stream_chat", side_effect=turns):
            events = self.stream(cookie, sid, "Add the prayer book")
        kinds = [e["type"] for e in events]
        self.assertEqual(kinds[-1], "done")
        for kind in ("thinking", "reasoning", "tool_start", "tool_end", "collection", "text"):
            self.assertIn(kind, kinds)
        ends = [e for e in events if e["type"] == "tool_end"]
        self.assertEqual([e["ok"] for e in ends], [True, False])
        # The collection is already up to date before the reply is written.
        update = next(e for e in events if e["type"] == "collection")
        self.assertEqual([i["book_id"] for i in update["session"]["items"]], ["namaz-ki-ahmiyat"])
        saved = events[-1]["session"]["messages"][-1]
        self.assertEqual(saved["content"], "Added it.")
        self.assertEqual([e["type"] for e in saved["tool_events"]], ["reasoning", "tool", "tool"])

    def test_model_that_only_reasons_still_gets_an_answer(self):
        cookie, _, _ = self.login("empty@example.com")
        sid = self.new_session(cookie)
        with mock.patch("maktaba.llm.stream_chat", side_effect=[model_reply(""), model_reply("Here you go.")]):
            events = self.stream(cookie, sid, "Hello")
        self.assertEqual(events[-1]["session"]["messages"][-1]["content"], "Here you go.")

    def test_model_failure_reports_saved_changes(self):
        from maktaba.llm import LLMError
        cookie, _, _ = self.login("fail@example.com")
        sid = self.new_session(cookie)
        with mock.patch("maktaba.llm.stream_chat", side_effect=[
            model_reply(calls=[("add_book", {"lang": "ur", "book_id": "namaz-ki-ahmiyat"})]), LLMError("down"),
        ]):
            events = self.stream(cookie, sid, "Add it")
        reply = events[-1]["session"]["messages"][-1]["content"]
        self.assertIn("These changes were saved", reply)
        self.assertIn("نماز کی اہمیت", reply)

    def test_stop_and_one_turn_at_a_time(self):
        cookie, _, _ = self.login("stop@example.com")
        sid = self.new_session(cookie)
        started = threading.Event()

        def slow(messages, *, on_text, cancelled, **_):
            on_text("Partial")
            started.set()
            for _i in range(500):
                if cancelled():
                    break
                threading.Event().wait(0.01)
            return model_reply("Partial")

        events = []
        with mock.patch("maktaba.llm.stream_chat", side_effect=slow):
            worker = threading.Thread(target=lambda: events.extend(self.stream(cookie, sid, "Long job")))
            worker.start()
            self.assertTrue(started.wait(5))
            status, _, _ = self.request("POST", f"/api/sessions/{sid}/messages", {"message": "Another"}, headers={"Cookie": cookie})
            self.assertEqual(status, 409)
            other, _, _ = self.login("stop2@example.com")
            status, _, _ = self.request("POST", f"/api/sessions/{sid}/cancel", headers={"Cookie": other})
            self.assertEqual(status, 404)
            status, _, data = self.request("POST", f"/api/sessions/{sid}/cancel", headers={"Cookie": cookie})
            self.assertTrue(json.loads(data)["cancelled"])
            worker.join(5)
        self.assertIn("Stopped", events[-1]["session"]["messages"][-1]["content"])
        self.assertFalse(events[-1]["session"]["running"])

    def test_stop_does_not_wait_for_a_slow_tool(self):
        cookie, _, _ = self.login("slowtool@example.com")
        sid = self.new_session(cookie)
        started, release = threading.Event(), threading.Event()

        def slow_read(*_):
            started.set()
            release.wait(20)
            return {}

        events = []
        with mock.patch("maktaba.llm.stream_chat", return_value=model_reply(calls=[("read_pages", {})])), \
                mock.patch("maktaba.agent_tools.AgentToolbox.tool_read_pages", slow_read):
            worker = threading.Thread(target=lambda: events.extend(self.stream(cookie, sid, "Read it")))
            worker.start()
            self.assertTrue(started.wait(5))
            self.request("POST", f"/api/sessions/{sid}/cancel", headers={"Cookie": cookie})
            worker.join(3)
            finished = not worker.is_alive()
            release.set()
            worker.join(5)
        self.assertTrue(finished)
        self.assertIn("Stopped", events[-1]["session"]["messages"][-1]["content"])

    def test_shared_reading_is_limited_to_what_was_shared(self):
        cookie, _, _ = self.login("share@example.com", "Sharer")
        auth = {"Cookie": cookie}
        sid = self.new_session(cookie, "Prayer <b>books</b>")
        whole = self.add_book(cookie, sid, note="Start here")
        part = self.add_book(cookie, sid, kind="excerpt", page_start=1, page_end=1, text="x")
        self.assertEqual(self.request("GET", f"/api/public/sessions/none/items/{whole}/page")[0], 404)
        _, _, data = self.request("PATCH", f"/api/sessions/{sid}", {"is_public": True}, headers=auth)
        url = json.loads(data)["session"]["public_url"]
        slug = url.rsplit("/", 1)[-1]

        status, headers, body = self.request("GET", url)
        page = body.decode()
        self.assertEqual(status, 200)
        self.assertIn(f'href="/share/{slug}/read/{whole}"', page)
        self.assertIn("https://archive.org/details/namaz-ki-ahmiyat", page)
        self.assertIn("Prayer &lt;b&gt;books&lt;/b&gt;", page)
        self.assertNotIn("share@example.com", page)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(self.request("GET", f"/share/{slug}/read/{whole}")[0], 200)

        base = f"/api/public/sessions/{slug}/items"
        self.assertEqual(self.request("GET", f"{base}/{whole}/page?page=2")[0], 200)
        self.assertEqual(self.request("GET", f"{base}/{part}/page?page=1")[0], 200)
        self.assertEqual(self.request("GET", f"{base}/{part}/page?page=2")[0], 403)
        self.assertEqual(self.request("GET", f"{base}/{part}/image?page=2")[0], 403)
        _, _, data = self.request("GET", f"{base}/{part}/info")
        self.assertEqual((json.loads(data)["first_page"], json.loads(data)["last_page"]), (1, 1))
        self.assertNotIn("original_key", data.decode())

        # Another reader keeps an independent copy.
        self.assertEqual(self.request("POST", f"/api/shared/{slug}/copy")[0], 401)
        other, _, _ = self.login("copy@example.com")
        status, _, data = self.request("POST", f"/api/shared/{slug}/copy", headers={"Cookie": other})
        self.assertEqual(status, 201)
        self.assertEqual(len(json.loads(data)["session"]["items"]), 2)
        self.assertFalse(json.loads(data)["session"]["is_public"])

        # Stopping retires the link; sharing again issues a different one.
        self.request("PATCH", f"/api/sessions/{sid}", {"is_public": False}, headers=auth)
        self.assertEqual(self.request("GET", url)[0], 404)
        self.assertEqual(self.request("GET", f"{base}/{whole}/page")[0], 404)
        _, _, data = self.request("PATCH", f"/api/sessions/{sid}", {"is_public": True}, headers=auth)
        self.assertNotEqual(json.loads(data)["session"]["public_url"], url)

    def test_every_page_sends_exactly_one_response(self):
        cookie, _, _ = self.login("one@example.com")
        sid = self.new_session(cookie)
        _, _, data = self.request("PATCH", f"/api/sessions/{sid}", {"is_public": True}, headers={"Cookie": cookie})
        url = json.loads(data)["session"]["public_url"]
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            for path in (url, "/share/missing", "/read", "/", "/favicon.ico", "/api/health"):
                conn.request("GET", path)
                resp = conn.getresponse()
                resp.read()
                # A stray second response would be read as the answer to this request.
                conn.request("GET", "/robots.txt")
                follow = conn.getresponse()
                self.assertTrue(follow.read().startswith(b"User-agent"), path)
        finally:
            conn.close()

    def test_api_token_cannot_manage_tokens(self):
        cookie, token, _ = self.login("tokens@example.com")
        bearer = {"Authorization": f"Bearer {token}"}
        self.assertEqual(self.request("GET", "/api/sessions", headers=bearer)[0], 200)
        self.assertEqual(self.request("GET", "/api/tokens", headers=bearer)[0], 403)
        self.assertEqual(self.request("POST", "/api/tokens", {"label": "more"}, headers=bearer)[0], 403)
        self.assertEqual(self.request("DELETE", "/api/tokens/1", headers=bearer)[0], 403)
        # A bad token is an error even when a valid cookie is present.
        self.assertEqual(self.request("GET", "/api/sessions", headers={"Cookie": cookie, "Authorization": "Bearer bad"})[0], 401)

    def test_item_fields_and_private_headers(self):
        cookie, _, _ = self.login("fields@example.com")
        sid = self.new_session(cookie)
        self.add_book(cookie, sid, session_id="other", user_id=1, meta={"x": 1})
        _, headers, _ = self.request("GET", f"/api/sessions/{sid}", headers={"Cookie": cookie, "Origin": "https://evil.example"})
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")

    def test_unread_body_never_becomes_the_next_request(self):
        smuggled = b"GET /api/health HTTP/1.1\r\nHost: x\r\n\r\n"
        length = str(len(smuggled)).encode()
        chunked = b"%x\r\n%s\r\n0\r\n\r\n" % (len(smuggled), smuggled)
        cases = [
            b"POST /x HTTP/1.1\r\nHost: h\r\nContent-Length: " + length + b"\r\n\r\n" + smuggled,
            b"GET /robots.txt HTTP/1.1\r\nHost: h\r\nContent-Length: " + length + b"\r\n\r\n" + smuggled,
            b"OPTIONS /mcp HTTP/1.1\r\nHost: h\r\nContent-Length: " + length + b"\r\n\r\n" + smuggled,
            b"GET /classic HTTP/1.1\r\nHost: h\r\nAccept: text/html\r\nContent-Length: " + length + b"\r\n\r\n" + smuggled,
            b"GET /robots.txt HTTP/1.1\r\nHost: h\r\nTransfer-Encoding: chunked\r\n\r\n" + chunked,
            b"POST /api/auth/dev-login HTTP/1.1\r\nHost: h\r\nTransfer-Encoding: chunked\r\n\r\n" + chunked,
        ]
        for raw in cases:
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
                sock.sendall(raw)
                received = b""
                try:
                    while chunk := sock.recv(65536):
                        received += chunk
                except ConnectionResetError:
                    pass
            self.assertEqual(received.count(b"HTTP/1.1 "), 1, raw[:60])
            self.assertIn(b"Connection: close", received)

    def test_malformed_requests_still_get_an_answer(self):
        for raw, status in ((b"nonsense\r\n\r\n", b"400"),
                            (b"GET /api/me HTTP/1.1\r\nHost: h\r\nAuthorization: Bearer \r\nConnection: close\r\n\r\n", b"401"),
                            (b"POST /api/auth/dev-login HTTP/1.1\r\nHost: h\r\nExpect: 100-continue\r\nConnection: close\r\n"
                             b"Content-Length: 2\r\n\r\n{}", b"100 Continue")):
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
                sock.sendall(raw)
                self.assertIn(status, sock.recv(65536).split(b"\r\n", 1)[0], raw)

    def test_sign_in_never_leaves_the_site(self):
        from maktaba.auth import sanitize_next
        for bad in ("//evil.example", "/\t/evil.example", "/\n/evil.example", "/\\evil.example", "https://evil.example", "evil"):
            self.assertEqual(sanitize_next(bad), "/", bad)
        self.assertEqual(sanitize_next("/share/abc?save=1"), "/share/abc?save=1")

    def test_chat_cannot_publish_without_the_user(self):
        cookie, token, _ = self.login("confirm@example.com")
        sid = self.new_session(cookie)

        def turns(messages, **_):
            if messages[-1]["role"] == "tool":
                self.assertIn("awaiting_user", messages[-1]["content"])
                return model_reply("Press the button to share it.")
            return model_reply(calls=[("publish_collection", {"public": True})])

        with mock.patch("maktaba.llm.stream_chat", side_effect=turns):
            status, _, data = self.request("POST", f"/api/sessions/{sid}/messages", {"message": "share this"}, headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        session = json.loads(data)["session"]
        self.assertFalse(session["is_public"])
        self.assertEqual([e.get("action") for e in session["messages"][-1]["tool_events"] if e["type"] == "tool"], ["share"])
        # A remote agent holding the user's token asked for it explicitly.
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "publish_collection", "arguments": {"session_id": sid}}}
        status, _, data = self.request("POST", "/mcp", call, headers={"Authorization": f"Bearer {token}"})
        self.assertIn("/share/", data.decode())
        call["params"]["arguments"]["public"] = "false"
        status, _, data = self.request("POST", "/mcp", call, headers={"Authorization": f"Bearer {token}"})
        self.assertTrue(json.loads(data)["result"]["isError"])

    def test_old_share_links_and_deleted_collections_are_gone(self):
        cookie, _, user = self.login("gone@example.com")
        sid = self.new_session(cookie)
        store = self.server.assistant.store
        path = Path(self.server.assistant.artifacts_root) / "gone.epub"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"PK")
        art = store.add_artifact(sid, user["id"], "epub", "Gone", "application/epub+zip", "gone.epub", str(path), 2)

        def share(on):
            _, _, data = self.request("PATCH", f"/api/sessions/{sid}", {"is_public": on}, headers={"Cookie": cookie})
            return json.loads(data)["session"]["public_url"].rsplit("/", 1)[-1]

        first = share(True)
        self.assertEqual(self.request("GET", f"/api/public/sessions/{first}/artifacts/{art['id']}/content")[0], 200)
        share(False)
        second = share(True)
        self.assertEqual(self.request("GET", f"/api/public/sessions/{first}/artifacts/{art['id']}/content")[0], 404)
        self.assertEqual(self.request("GET", f"/api/public/sessions/{second}/artifacts/{art['id']}/content")[0], 200)
        self.assertEqual(self.request("DELETE", f"/api/sessions/{sid}", headers={"Cookie": cookie})[0], 200)
        self.assertFalse(path.exists())
        self.assertEqual(self.request("GET", f"/api/artifacts/{art['id']}/content", headers={"Cookie": cookie})[0], 404)
        self.assertEqual(self.request("GET", f"/share/{second}")[0], 404)

    def test_remote_agents_share_the_chat_limits(self):
        _, token, _ = self.login("limits@example.com")
        bearer = {"Authorization": f"Bearer {token}", "A2A-Version": "1.0"}
        ping = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        _, _, data = self.request("POST", "/mcp", [ping] * 21, headers=bearer)
        self.assertIn("batch", json.loads(data)["error"]["message"])
        send = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {
            "message": {"messageId": "m0", "role": "ROLE_USER", "parts": [{"text": "hello"}]}}}
        with mock.patch("maktaba.llm.stream_chat", return_value=model_reply("See [a book](read?lang=ur&id=x) and [another](https://read?lang=ur&id=y).")):
            _, _, data = self.request("POST", "/a2a", send, headers=bearer)
        self.assertEqual(len(re.findall(r"\]\(https?://[^/)]+/read\?lang=ur", data.decode())), 2)
        with mock.patch.dict(os.environ, {"MAKTABA_CHAT_DAILY_LIMIT": "0"}), mock.patch("maktaba.llm.stream_chat") as model:
            _, _, data = self.request("POST", "/a2a", {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {
                "message": {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "hello"}]}}}, headers=bearer)
        self.assertIn("message limit", json.loads(data)["error"]["message"])
        model.assert_not_called()

    def test_dropped_audio_still_counts_against_the_budget(self):
        from maktaba import speech
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.headers.get.return_value = "audio/mpeg"
        response.read.return_value = b"x" * 100
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {
            "MAKTABA_TTS_USAGE_LOG": f"{tmp}/usage.jsonl", "MAKTABA_TTS_DAILY_BUDGET_USD": "0.15", "OPENROUTER_API_KEY": "test",
        }), mock.patch("urllib.request.urlopen", return_value=response):
            stream = speech.stream_speech("a" * 4000, "en", "male")
            next(stream)
            stream.close()
            spent = speech._daily_spend()
            self.assertGreater(spent, 0)
            with mock.patch.dict(os.environ, {"MAKTABA_TTS_DAILY_BUDGET_USD": str(spent * 1.5)}), self.assertRaises(speech.SpeechError):
                next(speech.stream_speech("a" * 4000, "en", "male"))

    def test_ipv6_visitors_are_limited_by_network(self):
        wrong = {"username": "admin", "password": "nope"}
        for i in range(10):
            self.request("POST", "/api/auth/basic-login", wrong, headers={"CF-Connecting-IP": f"2001:db8:1:2::{i:x}"})
        self.assertEqual(self.request("POST", "/api/auth/basic-login", wrong, headers={"CF-Connecting-IP": "2001:db8:1:2:ffff::1"})[0], 429)
        self.assertEqual(self.request("POST", "/api/auth/basic-login", wrong, headers={"CF-Connecting-IP": "2001:db8:1:3::1"})[0], 401)

    def test_login_limit_follows_the_visitor(self):
        wrong = {"username": "admin", "password": "nope"}
        for _ in range(10):
            self.assertEqual(self.request("POST", "/api/auth/basic-login", wrong, headers={"CF-Connecting-IP": "203.0.113.9"})[0], 401)
        self.assertEqual(self.request("POST", "/api/auth/basic-login", wrong, headers={"CF-Connecting-IP": "203.0.113.9"})[0], 429)
        # Someone else is unaffected.
        self.assertEqual(self.request("POST", "/api/auth/basic-login", wrong, headers={"CF-Connecting-IP": "203.0.113.10"})[0], 401)


if __name__ == "__main__":
    unittest.main()
