"""Tests for turn feedback API, chat-link import, privacy and retrieval for learning."""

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


class FeedbackApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="maktaba-feedback-"))
        cls.db_path = cls.tmp / "catalog.sqlite"
        write_catalog_fixture(cls.db_path)
        cls.library_db = cls.tmp / "library.sqlite"
        write_library_fixture(cls.library_db)
        cls.env = mock.patch.dict(os.environ, {
            "MAKTABA_DEV_LOGIN": "1",
            "MAKTABA_AUTH_USER": "admin",
            "MAKTABA_AUTH_PASSWORD": "test-admin-password",
            "MAKTABA_ADMIN_EMAIL": "admin@localhost",
            "OPENROUTER_API_KEY": "",
            "MAKTABA_LLM_KEY_FILE": "/nonexistent-key-file",
            "MAKTABA_BUCKET": "",
            "MAKTABA_LIBRARY_DB": str(cls.library_db),
            "MAKTABA_EVAL_STORE_DIR": str(cls.tmp / "eval"),
            "MAKTABA_GOOGLE_CLIENT_ID": "",
            "MAKTABA_GOOGLE_CLIENT_SECRET": "",
        })
        cls.env.start()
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
        try:
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, dict(resp.getheaders()), data
        finally:
            conn.close()

    def login(self, email):
        status, headers, _ = self.request("POST", "/api/auth/dev-login", {"email": email, "name": email.split("@")[0]})
        self.assertEqual(status, 200)
        return (headers.get("Set-Cookie") or "").split(";", 1)[0]

    def make_pair(self, cookie, question="What is tawassul?", answer="Original reply."):
        st, _, data = self.request("POST", "/api/sessions", {"title": "fb", "language": "en"}, headers={"Cookie": cookie})
        sid = json.loads(data)["session"]["id"]
        # find user id from session list via store
        sessions = self.server.accounts.list_sessions  # noqa: F841
        with self.server.accounts._connect() as con:
            uid = con.execute("SELECT user_id FROM agent_sessions WHERE id=?", (sid,)).fetchone()["user_id"]
        u = self.server.accounts.add_message(sid, uid, "user", question)
        a = self.server.accounts.add_message(sid, uid, "assistant", answer)
        return sid, u["id"], a["id"]

    def test_turn_feedback_merge_privacy_and_export(self):
        alice = self.login("alice-fb@example.com")
        bob = self.login("bob-fb@example.com")
        sid, umid, amid = self.make_pair(alice, "What is tawassul?", "Secret private answer from Alice")

        # Unauthenticated rejected.
        st, _, _ = self.request("POST", "/api/feedback", {"question": "q", "good_answer": "a"})
        self.assertEqual(st, 401)

        # Rating down saved.
        st, _, data = self.request("POST", "/api/feedback", {
            "session_id": sid, "assistant_message_id": amid, "user_message_id": umid,
            "question": "What is tawassul?", "answer": "Secret private answer from Alice", "rating": "down",
        }, headers={"Cookie": alice})
        self.assertIn(st, (200, 201))
        fid = json.loads(data)["feedback"]["id"]

        # Suggested answer update must not wipe rating.
        st, _, data = self.request("POST", "/api/feedback", {
            "session_id": sid, "assistant_message_id": amid,
            "question": "What is tawassul?", "answer": "Secret private answer from Alice",
            "good_answer": "Better answer with source references", "comment": "needs citation",
        }, headers={"Cookie": alice})
        fb = json.loads(data)["feedback"]
        self.assertEqual(fb["rating"], "down")
        self.assertEqual(fb["suggested_answer"], "Better answer with source references")

        # Session view attaches feedback summary to assistant message.
        st, _, data = self.request("GET", f"/api/sessions/{sid}", headers={"Cookie": alice})
        msgs = json.loads(data)["session"]["messages"]
        amsg = next(m for m in msgs if m["role"] == "assistant")
        self.assertEqual(amsg["feedback"]["rating"], "down")

        # Other user cannot patch or delete Alice's feedback, and cannot list it.
        st, _, _ = self.request("PATCH", f"/api/feedback/{fid}", {"comment": "hijack"}, headers={"Cookie": bob})
        self.assertEqual(st, 404)
        st, _, _ = self.request("DELETE", f"/api/feedback/{fid}", headers={"Cookie": bob})
        self.assertEqual(st, 404)
        st, _, data = self.request("GET", "/api/feedback", headers={"Cookie": bob})
        self.assertEqual(len(json.loads(data)["feedback"]), 0)

        # Link import of Alice's private session by Bob must NOT leak Alice's private answer.
        st, _, data = self.request("POST", "/api/feedback", {
            "chat_url": f"http://127.0.0.1:{self.port}/chat/?c={sid}",
            "question": "Specific Q from link", "good_answer": "Bob's good answer",
        }, headers={"Cookie": bob})
        self.assertEqual(st, 201)
        bob_fb = json.loads(data)["feedback"]
        self.assertNotIn("Secret private answer", bob_fb["answer"])
        self.assertEqual(bob_fb["question"], "Specific Q from link")

        # Link import of Alice's OWN session auto-fills original answer when omitted.
        st, _, data = self.request("POST", "/api/feedback", {
            "chat_url": f"https://example.com/chat/?c={sid}",
            "question": "What is tawassul?", "good_answer": "Owner's improved answer",
        }, headers={"Cookie": alice})
        self.assertEqual(st, 201)
        own_fb = json.loads(data)["feedback"]
        self.assertEqual(own_fb["answer"], "Secret private answer from Alice")
        self.assertEqual(own_fb["assistant_message_id"], amid)

        # Retrieval for agent improvement finds the relevant suggested answer.
        examples = self.server.accounts.feedback_examples_for(0, "tawassul")  # user 0 -> only admin-approved rows (none yet)
        self.assertEqual(examples, [])
        with self.server.accounts._connect() as con:
            uid = con.execute("SELECT user_id FROM turn_feedback WHERE id=?", (fid,)).fetchone()["user_id"]
        examples = self.server.accounts.feedback_examples_for(uid, "explain tawassul")
        self.assertTrue(any(e["suggested_answer"] == "Owner's improved answer" for e in examples))
        # Other users do not get unapproved private examples.
        self.assertEqual(self.server.accounts.feedback_examples_for(uid + 99999, "tawassul"), [])

        # Export JSONL returns SFT message pairs.
        st, headers, data = self.request("GET", "/api/feedback/export?format=jsonl", headers={"Cookie": alice})
        self.assertEqual(st, 200)
        lines = [json.loads(l) for l in data.decode("utf-8").splitlines() if l.strip()]
        self.assertTrue(any(item["messages"][1]["content"] == "Owner's improved answer" for item in lines))
