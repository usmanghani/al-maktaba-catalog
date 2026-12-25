#!/usr/bin/env python3
"""Detached consumer worker for the Maktaba ingestion queue.

Claims leased tasks from SQLite (WAL), fetches the catalog row, runs the shared
download/extract/upload pipeline, and records result/latency/errors. It is designed
to run under systemd as maktaba-queue-worker@<n>, independent of any parent agent.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from ingest_library import (
    DEFAULT_BUCKET,
    DEFAULT_CATALOG_DB,
    DEFAULT_LIBRARY_DB,
    DEFAULT_PROFILE,
    DEFAULT_WORK_DIR,
    ingest_one,
    init_library_db,
)
from maktaba.queue_store import (
    claim_task,
    complete_task,
    connect_queue,
    enqueue_index_task,
    init_queue,
    register_worker,
    requeue_task,
    worker_clear_task,
    worker_heartbeat,
    worker_set_task,
    worker_stop,
)

STOP = threading.Event()
WORKER_ID = "worker"


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"{ts} [{WORKER_ID}] {msg}", flush=True)


def is_permanent_failure(text: str) -> bool:
    low = (text or "").lower()
    return any(k in low for k in (
        "html_response", "html_file", "http_404", "http_403", "http_410",
        "not_found", "invalid_url", "dead_link", "no_pdf_url",
    ))


def write_state(state_dir: Path, state: Dict[str, Any]) -> None:
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        path = state_dir / f"{WORKER_ID}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


class Heartbeat(threading.Thread):
    def __init__(self, queue_db: Path, worker_id: str, lease_seconds: int, interval: float):
        super().__init__(daemon=True)
        self.queue_db = queue_db
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        self.interval = interval
        self.halt = threading.Event()

    def run(self) -> None:
        while not self.halt.wait(self.interval):
            con = None
            try:
                con = connect_queue(self.queue_db)
                worker_heartbeat(con, self.worker_id, self.lease_seconds)
            except Exception as exc:
                if con is not None:
                    try:
                        con.rollback()
                    except Exception:
                        pass
                log(f"HEARTBEAT error: {type(exc).__name__}: {exc}")
            finally:
                if con is not None:
                    try:
                        con.close()
                    except Exception:
                        pass


def fetch_catalog_row(cat_con: sqlite3.Connection, lang: str, book_id: str) -> Optional[Dict[str, Any]]:
    row = cat_con.execute(
        "SELECT lang, book_id, title, author, fann, maslak, century, downloads, year, source, page, pdf "
        "FROM books WHERE lang = ? AND book_id = ?",
        (lang, book_id),
    ).fetchone()
    return dict(row) if row else None


def main(argv: Optional[list] = None) -> int:
    global WORKER_ID
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--worker-id", default=os.environ.get("MAKTABA_WORKER_ID", ""))
    parser.add_argument("--queue-db", default="/data/maktaba/queue.sqlite")
    parser.add_argument("--catalog-db", default=DEFAULT_CATALOG_DB)
    parser.add_argument("--library-db", default=DEFAULT_LIBRARY_DB)
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--profile", default=DEFAULT_PROFILE)
    parser.add_argument("--work-dir", default=DEFAULT_WORK_DIR)
    parser.add_argument("--state-dir", default="/data/maktaba/queue-workers")
    parser.add_argument("--max-mb", type=float, default=20.0)
    parser.add_argument("--min-text-chars", type=int, default=400)
    parser.add_argument("--lease-seconds", type=int, default=300)
    parser.add_argument("--heartbeat-seconds", type=float, default=30.0)
    parser.add_argument("--max-per-source", type=int, default=2)
    parser.add_argument("--max-per-source-archive", type=int, default=6)
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    args = parser.parse_args(argv)

    WORKER_ID = args.worker_id or f"{socket.gethostname().split('.')[0]}-{os.getpid()}"
    queue_db = Path(args.queue_db)
    state_dir = Path(args.state_dir)
    worker_work_dir = Path(args.work_dir) / "workers" / WORKER_ID
    worker_work_dir.mkdir(parents=True, exist_ok=True)
    max_bytes = int(args.max_mb * 1024 * 1024)

    qcon = init_queue(queue_db)
    cat_con = sqlite3.connect(Path(args.catalog_db).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    cat_con.row_factory = sqlite3.Row
    cat_con.execute("PRAGMA busy_timeout=30000")
    lib_con = None
    for _ in range(10):
        try:
            lib_con = init_library_db(Path(args.library_db))
            break
        except sqlite3.OperationalError as exc:
            log(f"library init busy: {exc}")
            time.sleep(2)
    if lib_con is None:
        raise SystemExit("could not initialize library database")
    lib_con.execute("PRAGMA busy_timeout=30000")

    def on_signal(signum, _frame):
        log(f"SIGNAL {signum}; finishing current task then exiting")
        STOP.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    register_worker(qcon, WORKER_ID, os.getpid(), socket.gethostname())
    hb = Heartbeat(queue_db, WORKER_ID, args.lease_seconds, args.heartbeat_seconds)
    hb.start()
    counts = {"done": 0, "skipped": 0, "failed": 0}
    started = time.time()
    base_state = {
        "worker_id": WORKER_ID,
        "pid": os.getpid(),
        "queue_db": str(queue_db),
        "started_at": started,
        "max_per_source": args.max_per_source,
    }
    log(
        f"START pid={os.getpid()} lease={args.lease_seconds}s hb={args.heartbeat_seconds}s "
        f"max_per_source={args.max_per_source} max_mb={args.max_mb}"
    )
    last_idle_log = 0.0
    try:
        while not STOP.is_set():
            try:
                task = claim_task(
                    qcon, WORKER_ID, args.lease_seconds, args.max_per_source,
                    source_limits={"archive": args.max_per_source_archive, "index": 2},
                    allowed_types=["book", "discover", "archive_file", "index"],
                )
            except sqlite3.OperationalError as exc:
                try:
                    qcon.rollback()
                except Exception:
                    pass
                log(f"CLAIM busy/error: {exc}")
                STOP.wait(2.0)
                continue
            if task is None:
                now = time.time()
                if now - last_idle_log >= 60.0:
                    write_state(state_dir, {
                        **base_state, "status": "idle", "heartbeat_at": now,
                        "counts": counts, "current_task_id": None, "current_book": None,
                    })
                    log(f"IDLE counts={counts}")
                    last_idle_log = now
                STOP.wait(args.poll_seconds)
                continue

            task_id = task["id"]
            book_label = f"{task['lang']}/{task['book_id']}"
            worker_set_task(qcon, WORKER_ID, task_id, book_label)
            write_state(state_dir, {
                **base_state, "status": "working", "heartbeat_at": time.time(),
                "counts": counts, "current_task_id": task_id,
                "current_book": book_label, "attempt": task["attempts"],
            })
            t0 = time.time()
            log(
                f"START task={task_id} attempt={task['attempts']}/{task['max_attempts']} "
                f"source={task['source']} lang={task['lang']} fann={task['fann']} id={task['book_id'][:80]}"
            )
            inc_done = inc_skipped = inc_failed = 0
            retry_error: Optional[str] = None
            result_text = ""
            try:
                payload: Dict[str, Any] = {}
                try:
                    loaded = json.loads(task.get("payload") or "{}")
                    if isinstance(loaded, dict):
                        payload = loaded
                except Exception:
                    payload = {}
                task_type = task.get("task_type") or "book"
                if task_type == "index":
                    target_lang = str(payload.get("target_lang") or task["lang"])
                    target_book_id = str(payload.get("target_book_id") or task["book_id"])
                    from maktaba.search import reindex_book_from_con
                    reindex_book_from_con(lib_con, target_lang, target_book_id, wait=False)
                    result_text = "indexed"
                    complete_task(qcon, task_id, WORKER_ID, "done", result_text)
                    inc_done = 1
                    log(f"DONE task={task_id} duration={time.time()-t0:.2f}s result=indexed {target_lang}/{target_book_id[:60]}")
                elif task_type == "discover":
                    from maktaba.discovery import run_discovery
                    source = task.get("source") or ""
                    res = run_discovery(source, args.bucket, args.profile, worker_work_dir)
                    result_text = res
                    complete_task(qcon, task_id, WORKER_ID, "done", result_text)
                    inc_done = 1
                    log(f"DONE task={task_id} duration={time.time()-t0:.2f}s result={result_text}")
                else:
                    payload_cand = payload.get("candidate") if isinstance(payload.get("candidate"), dict) else None
                    if task_type == "archive_file" and payload_cand is not None:
                        cand = dict(payload_cand)
                        if not cand.get("book_id"):
                            cand["book_id"] = task["book_id"]
                        if not cand.get("lang"):
                            cand["lang"] = task["lang"]
                    else:
                        catalog_lang = payload.get("lang") or task["lang"]
                        catalog_bid = payload.get("catalog_book_id") or task["book_id"]
                        cand = fetch_catalog_row(cat_con, catalog_lang, catalog_bid)
                    if cand is None:
                        result_text = "skip:catalog_missing"
                        complete_task(qcon, task_id, WORKER_ID, "skipped", result_text)
                        inc_skipped = 1
                        log(f"SKIP task={task_id} duration={time.time()-t0:.2f}s result={result_text}")
                    else:
                        task_max_mb = float(args.max_mb or 0.0)
                        try:
                            payload_max_mb = float(payload.get("max_mb") or 0.0)
                        except (TypeError, ValueError):
                            payload_max_mb = 0.0
                        if payload_max_mb > 0:
                            task_max_mb = min(200.0, max(task_max_mb, payload_max_mb))
                        task_max_bytes = int(task_max_mb * 1024 * 1024)
                        preferred_archive_pdf = payload.get("archive_pdf") or cand.get("archive_pdf")
                        res = ingest_one(
                            cand, lib_con, args.bucket, args.profile, task_max_bytes,
                            args.min_text_chars, worker_work_dir, False,
                            preferred_archive_pdf=preferred_archive_pdf,
                            decouple_search=True,
                        )
                        if res.startswith("ingested"):
                            # Search indexing is a separate retrying task; Meili hiccups
                            # must never cause a PDF to be downloaded again.
                            try:
                                enqueue_index_task(
                                    qcon, cand.get("lang") or task["lang"],
                                    cand.get("book_id") or task["book_id"], reason=res[:120],
                                )
                            except Exception as exc:
                                log(f"INDEX_ENQUEUE error: {type(exc).__name__}: {exc}")
                        if res.startswith("ingested"):
                            result_text = res
                            complete_task(qcon, task_id, WORKER_ID, "done", result_text)
                            inc_done = 1
                            log(f"DONE task={task_id} duration={time.time()-t0:.2f}s result={result_text}")
                        elif res == "exists":
                            result_text = "skip:exists"
                            complete_task(qcon, task_id, WORKER_ID, "skipped", result_text)
                            inc_skipped = 1
                            log(f"SKIP task={task_id} duration={time.time()-t0:.2f}s result={result_text}")
                        elif is_permanent_failure(res):
                            result_text = "skip:dead_link:" + res[:200]
                            complete_task(qcon, task_id, WORKER_ID, "skipped", result_text)
                            inc_skipped = 1
                            log(f"SKIP task={task_id} duration={time.time()-t0:.2f}s result={result_text}")
                        elif "download_error" in res:
                            retry_error = res
                        else:
                            result_text = res
                            complete_task(qcon, task_id, WORKER_ID, "skipped", result_text)
                            inc_skipped = 1
                            log(f"SKIP task={task_id} duration={time.time()-t0:.2f}s result={result_text}")
            except Exception as exc:
                retry_error = f"{type(exc).__name__}: {exc}"
            if retry_error:
                if is_permanent_failure(retry_error):
                    result_text = "skip:dead_link:" + retry_error[:200]
                    complete_task(qcon, task_id, WORKER_ID, "skipped", result_text)
                    inc_skipped = 1
                    log(f"SKIP task={task_id} duration={time.time()-t0:.2f}s result={result_text}")
                    retry_error = None
            if retry_error:
                try:
                    delay = min(300.0, 30.0 * (2 ** max(0, task["attempts"] - 1)))
                    new_status = requeue_task(qcon, task_id, WORKER_ID, retry_error, delay)
                    if new_status == "failed":
                        inc_failed = 1
                        log(f"FAIL task={task_id} duration={time.time()-t0:.2f}s error={retry_error[:300]}")
                    else:
                        log(f"RETRY task={task_id} in={delay:.0f}s error={retry_error[:300]}")
                except Exception as exc:
                    log(f"REQUEUE error task={task_id}: {type(exc).__name__}: {exc}")

            counts["done"] += inc_done
            counts["skipped"] += inc_skipped
            counts["failed"] += inc_failed
            try:
                worker_clear_task(qcon, WORKER_ID, inc_done, inc_failed, inc_skipped)
            except sqlite3.OperationalError as exc:
                log(f"WORKER update error: {exc}")
            write_state(state_dir, {
                **base_state, "status": "idle", "heartbeat_at": time.time(),
                "counts": counts, "current_task_id": None, "current_book": None,
            })
    finally:
        hb.halt.set()
        hb.join(timeout=2.0)
        try:
            worker_stop(qcon, WORKER_ID)
            write_state(state_dir, {
                **base_state, "status": "stopped", "heartbeat_at": time.time(),
                "counts": counts, "current_task_id": None, "current_book": None,
            })
        except Exception as exc:
            log(f"STOP state error: {exc}")
        log(f"STOP counts={counts} uptime={time.time()-started:.1f}s")
        lib_con.close()
        cat_con.close()
        qcon.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
