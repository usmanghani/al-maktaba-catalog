#!/usr/bin/env python3
"""Bounded producer for the Maktaba ingestion work queue.

Runs forever as a detached systemd service. It watches the number of queued + leased
tasks and only enqueues when depth is below the high-water mark, with an additional
per-minute enqueue budget. This throttles production instead of just throttling workers.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import sqlite3
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from ingest_library import DEFAULT_BUCKET, DEFAULT_CATALOG_DB, DEFAULT_LIBRARY_DB, DEFAULT_PROFILE, DEFAULT_WORK_DIR
from ingest_library import upload_manifest
from maktaba.queue_store import enqueue_tasks, init_queue

ROOT = Path(__file__).resolve().parent
DEFAULT_REGISTRY = ROOT / "sources.json"
DEFAULT_WORKERS = 8

DEFAULT_SKIP_SOURCES = {"kitabosunnat", "rekhta", "telegram", "scribd", "idara"}

# SQL ordering priorities: text-rich sources first, archive.org OCR next, scanned PDFs last.
PRIORITY_SQL = """
CASE
  WHEN c.lang = 'ar' AND c.source = 'dawateislami' THEN 1000
  WHEN c.lang = 'en' AND c.source = 'alahazratnetwork' THEN 1000
  WHEN c.lang = 'ar' AND c.source = 'alahazratnetwork' THEN 900
  WHEN c.source = 'dawateislami' THEN 850
  WHEN c.source = 'alahazratnetwork' THEN 800
  WHEN c.source = 'aswajabooks' THEN 750
  WHEN c.source = 'gdrive' THEN 700
  WHEN c.source = 'archive' AND c.lang = 'hi' THEN 650
  WHEN c.source = 'archive' THEN 500
  WHEN c.source = 'archivefile' THEN 300
  WHEN c.source = 'ataunnabi' THEN 250
  WHEN c.source = 'alahazratnet' THEN 200
  ELSE 100
END
"""


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"{ts} [producer] {msg}", flush=True)


def load_registry(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log(f"registry load failed ({path}): {exc}; using defaults")
        return {}


def skip_sources_from_registry(reg: Dict[str, Any]) -> Set[str]:
    skip = set(DEFAULT_SKIP_SOURCES)
    for entry in reg.get("sources", []):
        if entry.get("producer_skip") and entry.get("id"):
            skip.add(entry["id"])
    return skip


def seed_discovery_tasks(qcon: sqlite3.Connection, reg: Dict[str, Any]) -> int:
    """Create one durable discovery task for each planned external source in sources.json."""
    rows = []
    for entry in reg.get("sources", []):
        sid = entry.get("id")
        if not sid or entry.get("status") != "planned":
            continue
        rows.append({
            "lang": "*",
            "book_id": f"__discover__:{sid}",
            "source": sid,
            "fann": "discovery",
            "priority": 2000 + int(entry.get("queue_priority") or 0),
            "task_type": "discover",
            "payload": {"source_id": sid},
            "max_attempts": 3,
        })
    return enqueue_tasks(qcon, rows)


def build_sql(langs: List[str], skip: Set[str], archive: bool, per_source_batch: int = 4) -> tuple[str, List[Any]]:
    placeholders = ",".join("?" for _ in langs)
    skip_ph = ",".join("?" for _ in skip)
    conditions = [f"c.lang IN ({placeholders})", f"c.source NOT IN ({skip_ph})"]
    if archive:
        conditions.append("(c.source = 'archive' OR (c.pdf IS NOT NULL AND c.pdf != ''))")
    else:
        conditions.append("c.pdf IS NOT NULL AND c.pdf != ''")
    # Known legacy-font/direct-PDF language combinations are skipped; OCR via archive is used instead.
    conditions.append("NOT (c.source = 'dawateislami' AND c.lang <> 'ar')")
    conditions.append("NOT (c.source = 'alahazratnetwork' AND c.lang NOT IN ('ar', 'en'))")
    # Limit each (source, lang) bucket per producer cycle so 8 workers are not head-of-line blocked
    # by a single host's per-source concurrency limit.
    sql = f"""
        SELECT lang, book_id, source, fann, downloads, priority FROM (
            SELECT c.lang, c.book_id, c.source, c.fann, c.downloads, {PRIORITY_SQL} AS priority,
                   ROW_NUMBER() OVER (
                       PARTITION BY c.source || ':' || c.lang
                       ORDER BY {PRIORITY_SQL} DESC, c.downloads DESC, c.id ASC
                   ) AS rn
            FROM catalog.books c
            LEFT JOIN tasks t ON t.lang = c.lang AND t.book_id = c.book_id
            LEFT JOIN library.library l ON l.lang = c.lang AND l.book_id = c.book_id
            WHERE t.id IS NULL AND l.book_id IS NULL
              AND {' AND '.join(conditions)}
        )
        WHERE rn <= ?
        ORDER BY rn ASC, priority DESC, downloads DESC
        LIMIT ?
    """
    return sql, [*langs, *sorted(skip), per_source_batch, 500]


def attach_readonly(con: sqlite3.Connection, catalog_db: Path, library_db: Path) -> None:
    """Attach catalog + library for efficient anti-join candidate selection (SELECT-only)."""
    con.execute("ATTACH DATABASE ? AS catalog", (str(catalog_db.resolve()),))
    con.execute("ATTACH DATABASE ? AS library", (str(library_db.resolve()),))


def enqueue_cycle(
    qcon: sqlite3.Connection,
    args: argparse.Namespace,
    skip: Set[str],
    rate_window: deque,
    seen_stats: Dict[str, int],
) -> int:
    now = time.time()
    free_gb = shutil.disk_usage("/data").free / 1e9
    if free_gb < args.min_free_gb:
        seen_stats["disk_throttled"] += 1
        if seen_stats["disk_throttled"] % 6 == 1:
            log(f"THROTTLE_DISK free={free_gb:.2f}GB min_free_gb={args.min_free_gb}")
        return 0
    pending = qcon.execute(
        "SELECT COUNT(*) FROM tasks WHERE status IN ('queued', 'leased')"
    ).fetchone()[0]
    if pending >= args.high_water:
        seen_stats["throttled"] += 1
        if seen_stats["throttled"] % 6 == 1:
            log(f"THROTTLE pending={pending} high_water={args.high_water}")
        return 0
    while rate_window and rate_window[0] < now - 60.0:
        rate_window.popleft()
    rate_left = max(0, args.max_per_min - len(rate_window))
    if rate_left <= 0:
        seen_stats["rate_limited"] += 1
        if seen_stats["rate_limited"] % 6 == 1:
            log(f"THROTTLE rate_window={len(rate_window)}/{args.max_per_min} per 60s")
        return 0
    budget = min(args.batch, args.high_water - pending, rate_left)
    if budget <= 0:
        return 0
    langs = [x.strip() for x in args.langs.split(",") if x.strip()]
    sql, params = build_sql(langs, skip, args.include_archive, args.per_source_batch)
    params[-1] = budget + min(200, args.batch * 5)  # fetch a little extra to absorb races
    try:
        rows = qcon.execute(sql, params).fetchall()
    except sqlite3.OperationalError as exc:
        log(f"candidate query failed: {exc}")
        return 0
    candidates = []
    current_priority = None
    for r in rows:
        if len(candidates) >= budget:
            break
        # Re-check known set inside the transaction-ish loop; INSERT OR IGNORE is the backstop.
        candidates.append(dict(r))
    if not candidates:
        log("NO CANDIDATES: catalog/queue/library exhausted or filters exclude all")
        return 0
    inserted = enqueue_tasks(qcon, candidates)
    # Approximate rate budget using accepted candidates (IGNORE duplicates don't count).
    for _ in range(inserted):
        rate_window.append(now)
    seen_stats["cycles"] += 1
    seen_stats["enqueued"] += inserted
    depth = qcon.execute("SELECT COUNT(*) FROM tasks WHERE status='queued'").fetchone()[0]
    log(f"ENQUEUE inserted={inserted}/{len(candidates)} queue_depth={depth} pending={pending}")
    return inserted


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--catalog-db", default=DEFAULT_CATALOG_DB)
    parser.add_argument("--library-db", default=DEFAULT_LIBRARY_DB)
    parser.add_argument("--queue-db", default="/data/maktaba/queue.sqlite")
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--profile", default=DEFAULT_PROFILE)
    parser.add_argument("--work-dir", default=DEFAULT_WORK_DIR)
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument("--high-water", type=int, default=64, help="max queued+leased tasks before producer stops")
    parser.add_argument("--batch", type=int, default=16, help="max tasks enqueued per cycle")
    parser.add_argument("--per-source-batch", type=int, default=4, help="max candidates per (source, lang) bucket per cycle")
    parser.add_argument("--max-per-min", type=int, default=60, help="max enqueues per 60s")
    parser.add_argument("--interval", type=float, default=10.0, help="producer polling interval seconds")
    parser.add_argument("--langs", default="ur,ar,en,hi")
    parser.add_argument("--include-archive", action="store_true", default=True)
    parser.add_argument("--no-archive", dest="include_archive", action="store_false")
    parser.add_argument("--manifest-refresh-seconds", type=float, default=60.0)
    parser.add_argument("--min-free-gb", type=float, default=10.0, help="stop enqueuing below this /data free space")
    parser.add_argument("--once", action="store_true", help="one cycle then exit (testing)")
    args = parser.parse_args(argv)

    registry = load_registry(Path(args.registry))
    skip = skip_sources_from_registry(registry)
    work_dir = Path(args.work_dir) / "producer"
    work_dir.mkdir(parents=True, exist_ok=True)

    qcon = init_queue(Path(args.queue_db))
    try:
        attach_readonly(qcon, Path(args.catalog_db), Path(args.library_db))
    except sqlite3.OperationalError as exc:
        log(f"attach failed: {exc}")
        return 2

    stop = False

    def on_signal(signum, _frame):
        nonlocal stop
        stop = True
        log(f"SIGNAL {signum}; stopping after current cycle")

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    rate_window: deque = deque()
    seen_stats = {"cycles": 0, "enqueued": 0, "throttled": 0, "rate_limited": 0, "disk_throttled": 0}
    last_manifest = 0.0
    seeded = seed_discovery_tasks(qcon, registry)
    log(
        f"START high_water={args.high_water} batch={args.batch} max_per_min={args.max_per_min} "
        f"interval={args.interval} archive={args.include_archive} skip={sorted(skip)} "
        f"seeded_discovery={seeded}"
    )
    # Re-assert planned discovery tasks once (no-op if they already exist).
    if seeded == 0:
        log("DISCOVERY tasks already present or none planned")

    while not stop:
        try:
            enqueue_cycle(qcon, args, skip, rate_window, seen_stats)
        except Exception as exc:
            log(f"cycle error: {type(exc).__name__}: {exc}")

        now = time.time()
        if now - last_manifest >= args.manifest_refresh_seconds:
            try:
                lib_con = sqlite3.connect(str(args.library_db), timeout=30)
                lib_con.row_factory = sqlite3.Row
                lib_con.execute("PRAGMA busy_timeout=30000")
                upload_manifest(lib_con, args.bucket, args.profile, work_dir)
                n = lib_con.execute("SELECT COUNT(*) FROM library").fetchone()[0]
                lib_con.close()
                last_manifest = now
                log(f"MANIFEST refreshed library_books={n}")
            except Exception as exc:
                log(f"manifest refresh failed: {type(exc).__name__}: {exc}")

        if args.once:
            break
        deadline = time.time() + args.interval
        while not stop and time.time() < deadline:
            time.sleep(min(1.0, max(0.05, deadline - time.time())))

    log(f"STOP cycles={seen_stats['cycles']} enqueued={seen_stats['enqueued']} "
        f"throttled={seen_stats['throttled']} rate_limited={seen_stats['rate_limited']}")
    qcon.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
