"""Tests for durable ingestion queue semantics and stats."""

import shutil
import tempfile
import time
import unittest
from pathlib import Path

from maktaba.queue_store import (
    claim_task,
    complete_task,
    connect_queue,
    enqueue_tasks,
    format_stats_text,
    init_queue,
    prometheus_lines,
    queue_stats,
    recover_expired,
    register_worker,
    requeue_task,
    worker_heartbeat,
    worker_set_task,
)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maktaba-queue-"))
        self.db = self.tmp / "queue.sqlite"
        self.con = init_queue(self.db)

    def tearDown(self):
        self.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _enqueue(self, items):
        return enqueue_tasks(self.con, items)

    def test_enqueue_dedupe_and_per_source_limit(self):
        n = self._enqueue([
            {"lang": "ar", "book_id": "a1", "source": "srcA", "fann": "fiqh", "priority": 100},
            {"lang": "ar", "book_id": "a2", "source": "srcA", "fann": "fiqh", "priority": 90},
            {"lang": "ar", "book_id": "b1", "source": "srcB", "fann": "quran", "priority": 80},
            {"lang": "ar", "book_id": "a1", "source": "srcA", "fann": "fiqh", "priority": 100},
        ])
        self.assertEqual(n, 3)
        self.assertEqual(self._enqueue([{"lang": "ar", "book_id": "a1", "source": "srcA"}]), 0)

        now = time.time()
        t1 = claim_task(self.con, "w1", lease_seconds=300, max_per_source=1, now=now)
        self.assertEqual(t1["book_id"], "a1")
        # srcA is at max_per_source=1, so the next claim must pick srcB, not a2.
        t2 = claim_task(self.con, "w2", lease_seconds=300, max_per_source=1, now=now)
        self.assertEqual(t2["book_id"], "b1")
        # Both sources are capped now.
        self.assertIsNone(claim_task(self.con, "w3", lease_seconds=300, max_per_source=1, now=now))

    def test_lease_expiry_requeue_and_failure(self):
        self._enqueue([{"lang": "ur", "book_id": "x", "source": "s", "max_attempts": 2}])
        now = time.time()
        t1 = claim_task(self.con, "w1", lease_seconds=10, max_per_source=2, now=now)
        self.assertEqual(t1["attempts"], 1)
        # Expired lease is recovered and reclaimable.
        r = recover_expired(self.con, now=now + 20)
        self.con.commit()
        self.assertEqual(r["requeued"], 1)
        t2 = claim_task(self.con, "w2", lease_seconds=10, max_per_source=2, now=now + 20)
        self.assertEqual(t2["book_id"], "x")
        self.assertEqual(t2["attempts"], 2)
        # A second lease expiry exhausts max_attempts -> failed.
        r = recover_expired(self.con, now=now + 40)
        self.con.commit()
        self.assertEqual(r["failed"], 1)
        self.assertIsNone(claim_task(self.con, "w3", lease_seconds=10, max_per_source=2, now=now + 40))

    def test_retry_backoff_and_terminal_failure(self):
        self._enqueue([{"lang": "ar", "book_id": "r", "source": "s", "max_attempts": 2}])
        now = time.time()
        t = claim_task(self.con, "w1", lease_seconds=300, max_per_source=2, now=now)
        status = requeue_task(self.con, t["id"], "w1", "network boom", delay_seconds=30)
        self.assertEqual(status, "queued")
        # Backoff makes it unavailable until available_at.
        self.assertIsNone(claim_task(self.con, "w2", lease_seconds=300, max_per_source=2, now=now + 10))
        t = claim_task(self.con, "w2", lease_seconds=300, max_per_source=2, now=now + 40)
        self.assertEqual(t["attempts"], 2)
        status = requeue_task(self.con, t["id"], "w2", "network boom again")
        self.assertEqual(status, "failed")

    def test_restarted_worker_gives_back_the_task_it_was_killed_with(self):
        self._enqueue([{"lang": "ar", "book_id": "a", "source": "s", "fann": "fiqh", "priority": 10}])
        register_worker(self.con, "w1", 1, "host")
        task = claim_task(self.con, "w1", max_per_source=1)
        self.assertIsNone(claim_task(self.con, "w2", max_per_source=1))
        register_worker(self.con, "w1", 2, "host")
        worker_heartbeat(self.con, "w1")
        self.assertEqual(claim_task(self.con, "w2", max_per_source=1)["id"], task["id"])
        # Killing the worker again uses up the last attempt instead of looping.
        register_worker(self.con, "w2", 3, "host")
        self.assertIsNone(claim_task(self.con, "w1", max_per_source=1))
        self.assertEqual(self.con.execute("SELECT status FROM tasks").fetchone()[0], "failed")

    def test_unreported_task_is_not_kept_alive_by_heartbeats(self):
        self._enqueue([{"lang": "ar", "book_id": b, "source": "s", "priority": 10} for b in "ab"])
        register_worker(self.con, "w1", 1, "host")
        lost = claim_task(self.con, "w1", lease_seconds=60)  # finished, but recording the result failed
        current = claim_task(self.con, "w1", lease_seconds=60)
        worker_set_task(self.con, "w1", current["id"], "b")
        worker_heartbeat(self.con, "w1", lease_seconds=600)
        later = claim_task(self.con, "w2", now=time.time() + 120)
        self.assertEqual(later["id"], lost["id"])
        self.assertIsNone(claim_task(self.con, "w2", max_per_source=9, now=time.time() + 121))

    def test_idle_polling_does_not_need_the_write_lock(self):
        self._enqueue([{"lang": "ar", "book_id": b, "source": "s", "priority": 10} for b in "ab"])
        claim_task(self.con, "w1", max_per_source=1)
        other = connect_queue(self.db, busy_timeout_ms=1)
        self.addCleanup(other.close)
        self.con.execute("BEGIN IMMEDIATE")
        self.assertIsNone(claim_task(other, "w2", max_per_source=1))
        self.con.rollback()
        self.assertIsNotNone(claim_task(other, "w2", max_per_source=2))

    def test_limits_count_per_type_when_asked(self):
        self._enqueue([{"lang": "ar", "book_id": "book", "source": "s", "priority": 9},
                       {"lang": "ar", "book_id": "scan", "source": "s", "priority": 5, "task_type": "ocr"}])
        claim_task(self.con, "w1", max_per_source=1)
        self.assertIsNone(claim_task(self.con, "o1", max_per_source=1, allowed_types=["ocr"]))
        self.assertEqual(claim_task(self.con, "o1", max_per_source=1, allowed_types=["ocr"],
                                    same_type_source_limit=True)["book_id"], "scan")

    def test_complete_and_stats(self):
        self._enqueue([
            {"lang": "ar", "book_id": "ok", "source": "s1", "fann": "fiqh", "priority": 10},
            {"lang": "en", "book_id": "skip", "source": "s2", "fann": "quran", "priority": 5},
        ])
        now = time.time()
        t1 = claim_task(self.con, "w1", lease_seconds=300, max_per_source=2, now=now)
        complete_task(self.con, t1["id"], "w1", "done", "ingested:10p")
        t2 = claim_task(self.con, "w2", lease_seconds=300, max_per_source=2, now=now + 1)
        complete_task(self.con, t2["id"], "w2", "skipped", "skip:no_text")
        # stale claim is rejected
        self.assertEqual(complete_task(self.con, 9999, "w1", "done"), 0)
        self.con.execute(
            "INSERT OR REPLACE INTO workers (worker_id, pid, hostname, started_at, heartbeat_at, status) "
            "VALUES ('w1', 1, 'host', ?, ?, 'active')", (time.time() - 10, time.time())
        )
        self.con.commit()
        stats = queue_stats(self.con, now=time.time() + 2)
        self.assertEqual(stats["counts"]["done"], 1)
        self.assertEqual(stats["counts"]["skipped"], 1)
        self.assertEqual(stats["throughput"]["last_1m"]["done"], 1)
        self.assertEqual(stats["throughput"]["last_1m"]["skipped"], 1)
        self.assertIn("queue depth=0", format_stats_text(stats))
        prom = prometheus_lines(stats)
        self.assertIn('maktaba_queue_tasks{status="done"} 1', prom)
        self.assertIn("maktaba_queue_throughput_tasks", prom)
        self.assertEqual(stats["latency_seconds"]["done_end_to_end"]["count"], 1)
        self.assertEqual(stats["workers"]["active"], 1)

    def test_task_type_payload_and_per_type_stats(self):
        n = self._enqueue([{
            "lang": "*", "book_id": "__discover__:openiti", "source": "openiti",
            "fann": "discovery", "task_type": "discover", "payload": {"source_id": "openiti"},
            "priority": 2000,
        }])
        self.assertEqual(n, 1)
        task = claim_task(self.con, "w1", lease_seconds=30, max_per_source=2, now=time.time())
        self.assertEqual(task["task_type"], "discover")
        self.assertEqual(task["payload"], '{"source_id": "openiti"}')
        complete_task(self.con, task["id"], "w1", "done", "discovered:openiti")
        stats = queue_stats(self.con, now=time.time() + 1)
        self.assertEqual(stats["per_type"]["discover"]["done"], 1)
        self.assertIn('maktaba_queue_type_tasks{type="discover",status="done"} 1', prometheus_lines(stats))

    def test_stats_empty_and_missing_db_readonly(self):
        stats = queue_stats(self.con)
        self.assertEqual(stats["queue_depth"], 0)
        self.assertEqual(stats["latency_seconds"]["done_end_to_end"]["count"], 0)
        self.assertIn('maktaba_queue_tasks{status="queued"} 0', prometheus_lines(stats))
        self.assertIsNotNone(connect_queue(self.db))


class MinPriorityClaimTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="maktaba-queue-minprio-"))
        self.con = init_queue(self.tmp / "queue.sqlite")

    def tearDown(self):
        self.con.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_min_priority_excludes_lower_priority_tasks(self):
        enqueue_tasks(self.con, [
            {"lang": "ar", "book_id": "low", "task_type": "ocr", "priority": 100, "source": "s"},
            {"lang": "ar", "book_id": "high", "task_type": "ocr", "priority": 9500, "source": "s"},
        ])
        t1 = claim_task(self.con, "w1", min_priority=9000, allowed_types=["ocr"])
        self.assertIsNotNone(t1)
        self.assertEqual(t1["book_id"], "high")
        complete_task(self.con, t1["id"], "w1", "done", "ok")
        # Only the low-priority task remains; min_priority=9000 must not claim it.
        self.assertIsNone(claim_task(self.con, "w1", min_priority=9000, allowed_types=["ocr"]))
        t2 = claim_task(self.con, "w1")
        self.assertIsNotNone(t2)
        self.assertEqual(t2["book_id"], "low")


if __name__ == "__main__":
    unittest.main()
