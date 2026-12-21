#!/usr/bin/env python3
"""Queue metrics monitor: JSON + Prometheus HTTP endpoints and state-file snapshots.

Detached systemd service exposing:
  GET http://127.0.0.1:8091/stats     full JSON stats (depth, leases, latencies, throughput, workers)
  GET http://127.0.0.1:8091/metrics   Prometheus text exposition
  GET http://127.0.0.1:8091/health    liveness + summary
Also writes /data/maktaba/queue-stats.json and logs a summary line every 30s to journald.
"""

from __future__ import annotations

import argparse
import json
import signal
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlparse

from maktaba.queue_store import (
    connect_queue,
    format_stats_text,
    init_queue,
    prometheus_lines,
    queue_stats,
)

STOP = threading.Event()
QUEUE_DB = Path("/data/maktaba/queue.sqlite")


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"{ts} [monitor] {msg}", flush=True)


def get_stats() -> Dict[str, Any]:
    con = init_queue(QUEUE_DB)
    try:
        return queue_stats(con)
    finally:
        con.close()


class Handler(BaseHTTPRequestHandler):
    server_version = "MaktabaQueueMonitor/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/health":
                stats = get_stats()
                body = json.dumps({
                    "ok": True,
                    "queue_depth": stats["queue_depth"],
                    "active_leases": stats["active_leases"],
                    "workers_active": stats["workers"]["active"],
                }).encode("utf-8")
                self._send(200, body, "application/json")
            elif path == "/stats":
                self._send(200, json.dumps(get_stats(), ensure_ascii=False).encode("utf-8"), "application/json")
            elif path == "/metrics":
                stats = get_stats()
                self._send(200, prometheus_lines(stats).encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")
            else:
                self._send(404, b'{"error":"not found"}\n', "application/json")
        except Exception as exc:
            body = json.dumps({"error": f"{type(exc).__name__}: {exc}"}).encode("utf-8")
            self._send(500, body, "application/json")


def write_atomic(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        log(f"state write failed: {exc}")


def main(argv: Optional[list] = None) -> int:
    global QUEUE_DB
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--queue-db", default="/data/maktaba/queue.sqlite")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--log-interval", type=float, default=30.0)
    parser.add_argument("--state-file", default="/data/maktaba/queue-stats.json")
    parser.add_argument("--once", action="store_true", help="print one stats snapshot and exit")
    parser.add_argument("--text", action="store_true", help="with --once: print compact text instead of JSON")
    args = parser.parse_args(argv)
    QUEUE_DB = Path(args.queue_db)

    if args.once:
        stats = get_stats()
        print(format_stats_text(stats) if args.text else json.dumps(stats, ensure_ascii=False, indent=2))
        return 0

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def on_signal(signum, _frame):
        STOP.set()
        log(f"SIGNAL {signum}; shutting down")

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    log(f"START http://{args.host}:{args.port} queue={QUEUE_DB} interval={args.interval}s")
    last_log = 0.0
    state_path = Path(args.state_file)
    try:
        while not STOP.is_set():
            try:
                stats = get_stats()
                write_atomic(state_path, json.dumps(stats, ensure_ascii=False, indent=1))
                now = time.time()
                if now - last_log >= args.log_interval:
                    log(format_stats_text(stats))
                    last_log = now
            except Exception as exc:
                log(f"cycle error: {type(exc).__name__}: {exc}")
            deadline = time.time() + args.interval
            while not STOP.is_set() and time.time() < deadline:
                time.sleep(min(0.5, max(0.05, deadline - time.time())))
    finally:
        server.shutdown()
        server.server_close()
        log("STOP")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
