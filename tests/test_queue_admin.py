"""Tests for internal loopback queue request admin and bulk producer filters."""

from __future__ import annotations

import argparse
import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

import queue_producer
from maktaba.queue_store import init_queue


def make_env():
    tmp = tempfile.TemporaryDirectory()
    root = Path(tmp.name)
    queue_db = root / "queue.sqlite"
    catalog_db = root / "catalog.sqlite"
    library_db = root / "library.sqlite"
    cat = sqlite3.connect(catalog_db)
    cat.execute("CREATE TABLE books (lang TEXT, book_id TEXT, source TEXT, fann TEXT, title TEXT)")
    cat.execute("INSERT INTO books VALUES ('ar','book-1','archive','fiqh','Book One')")
    cat.execute("INSERT INTO books VALUES ('ur','book-2','kitabosunnat','hadith','Book Two')")
    cat.commit(); cat.close()
    lib = sqlite3.connect(library_db)
    lib.execute("CREATE TABLE library (lang TEXT, book_id TEXT)")
    lib.commit(); lib.close()
    q = init_queue(queue_db)
    q.close()
    return tmp, root, str(queue_db), str(catalog_db), str(library_db)


class QueueAdminTests(unittest.TestCase):
    def test_request_enqueues_at_head_and_is_idempotent(self):
        tmp, root, qdb, cdb, ldb = make_env()
        try:
            con = queue_producer.admin_connection(qdb, cdb, ldb)
            try:
                res = queue_producer.request_book(con, "ar", "missing")
                self.assertEqual(res.get("http_status"), 404)
                res = queue_producer.request_book(con, "ar", "book-1", "head")
                self.assertEqual(res["status"], "queued")
                self.assertEqual(res["priority"], queue_producer.HEAD_PRIORITY)
                task_id = res["task_id"]
                row = con.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
                self.assertEqual(row["book_id"], queue_producer.request_task_id("ar", "book-1"))
                payload = json.loads(row["payload"])
                self.assertEqual(payload["catalog_book_id"], "book-1")
                self.assertTrue(payload["request"])
                # Idempotent: second request returns same task.
                res2 = queue_producer.request_book(con, "ar", "book-1")
                self.assertEqual(res2["task_id"], task_id)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)
                # Leased status maps to processing.
                con.execute("UPDATE tasks SET status='leased', worker_id='w', lease_until=9999999999 WHERE id=?", (task_id,))
                con.commit()
                self.assertEqual(queue_producer.book_request_status(con, "ar", "book-1")["status"], "processing")
                # Library row wins -> readable.
                con.execute("ATTACH DATABASE ? AS l2", (ldb,))
                con.execute("INSERT INTO library.library VALUES ('ar','book-1')")
                con.commit()
                self.assertEqual(queue_producer.book_request_status(con, "ar", "book-1")["status"], "readable")
            finally:
                con.close()
        finally:
            tmp.cleanup()

    def test_admin_http_is_loopback_requestable(self):
        tmp, root, qdb, cdb, ldb = make_env()
        server = None
        try:
            args = argparse.Namespace(
                queue_db=qdb, catalog_db=cdb, library_db=ldb,
                admin_host="127.0.0.1", admin_port=0,
            )
            server = queue_producer.start_admin_server(args)
            port = server.server_address[1]
            base = f"http://127.0.0.1:{port}"
            with urllib.request.urlopen(base + "/health", timeout=5) as resp:
                self.assertTrue(json.load(resp)["ok"])
            req = urllib.request.Request(
                base + "/request",
                data=json.dumps({"lang": "ur", "book_id": "book-2", "priority": "head"}).encode(),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.load(resp)
            self.assertEqual(data["status"], "queued")
            with urllib.request.urlopen(base + "/request?lang=ur&book_id=book-2", timeout=5) as resp:
                status = json.load(resp)
            self.assertEqual(status["status"], "queued")
        finally:
            if server is not None:
                server.shutdown(); server.server_close()
            tmp.cleanup()

    def test_producer_includes_all_pdf_sources(self):
        self.assertEqual(queue_producer.skip_sources_from_registry({}), set())
        sql, _ = queue_producer.build_sql(["ur", "ar"], set(), True, 4)
        self.assertNotIn("NOT (c.source = 'dawateislami'", sql)
        self.assertNotIn("NOT (c.source = 'alahazratnetwork'", sql)
        self.assertIn("c.source = 'archive'", sql)


if __name__ == "__main__":
    unittest.main()
