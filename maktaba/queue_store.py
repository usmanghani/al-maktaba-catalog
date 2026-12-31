"""Durable SQLite work queue for detachable ingestion producer/consumers.

Single-host queue using SQLite WAL: atomic claims with leases + heartbeats, per-source
concurrency limits, retry accounting, and latency/throughput snapshots for monitoring.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

QUEUE_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lang TEXT NOT NULL,
    book_id TEXT NOT NULL,
    source TEXT,
    fann TEXT,
    priority INTEGER NOT NULL DEFAULT 0,
    task_type TEXT NOT NULL DEFAULT 'book',
    payload TEXT,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'leased', 'done', 'failed', 'skipped')),
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 2,
    worker_id TEXT,
    lease_until REAL,
    created_at REAL NOT NULL,
    available_at REAL,
    started_at REAL,
    finished_at REAL,
    last_heartbeat REAL,
    result TEXT,
    error TEXT,
    UNIQUE(lang, book_id)
);
CREATE INDEX IF NOT EXISTS idx_tasks_claim
    ON tasks(status, available_at, priority DESC, id);
CREATE INDEX IF NOT EXISTS idx_tasks_source_status
    ON tasks(source, status, lease_until);
CREATE INDEX IF NOT EXISTS idx_tasks_finished
    ON tasks(finished_at);
CREATE INDEX IF NOT EXISTS idx_tasks_ready
    ON tasks(status, priority DESC, id);
CREATE INDEX IF NOT EXISTS idx_tasks_worker
    ON tasks(worker_id, status);

CREATE TABLE IF NOT EXISTS workers (
    worker_id TEXT PRIMARY KEY,
    pid INTEGER,
    hostname TEXT,
    started_at REAL,
    heartbeat_at REAL,
    current_task_id INTEGER,
    current_book TEXT,
    tasks_done INTEGER NOT NULL DEFAULT 0,
    tasks_failed INTEGER NOT NULL DEFAULT 0,
    tasks_skipped INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'active'
);
"""


def connect_queue(db_path: Path, busy_timeout_ms: int = 30000) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=busy_timeout_ms / 1000.0)
    con.row_factory = sqlite3.Row
    con.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    return con


def init_queue(db_path: Path) -> sqlite3.Connection:
    con = connect_queue(db_path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.executescript(QUEUE_SCHEMA)
    # Lightweight migration for queues created before task_type/payload existed.
    cols = {row[1] for row in con.execute("PRAGMA table_info(tasks)").fetchall()}
    if "task_type" not in cols:
        con.execute("ALTER TABLE tasks ADD COLUMN task_type TEXT NOT NULL DEFAULT 'book'")
    if "payload" not in cols:
        con.execute("ALTER TABLE tasks ADD COLUMN payload TEXT")
    con.commit()
    return con


def enqueue_tasks(con: sqlite3.Connection, candidates: Iterable[Dict[str, Any]]) -> int:
    now = time.time()
    rows = []
    for c in candidates:
        payload = c.get("payload")
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False)
        rows.append((
            c["lang"], c["book_id"], c.get("source") or "", c.get("fann") or "other",
            int(c.get("priority") or 0), c.get("task_type") or "book", payload,
            now, now, int(c.get("max_attempts") or 2),
        ))
    if not rows:
        return 0
    before = con.total_changes
    con.executemany(
        "INSERT OR IGNORE INTO tasks "
        "(lang, book_id, source, fann, priority, task_type, payload, created_at, available_at, max_attempts) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    con.commit()
    return con.total_changes - before


def enqueue_index_task(
    con: sqlite3.Connection,
    lang: str,
    book_id: str,
    reason: str = "",
    priority: int = 800,
) -> str:
    """Enqueue a deduplicated search-indexing task decoupled from ingestion."""
    import hashlib
    digest = hashlib.sha1(f"{lang}\0{book_id}".encode("utf-8")).hexdigest()[:24]
    synthetic_id = f"__index__:{lang}:{digest}"
    payload = json.dumps({"target_lang": lang, "target_book_id": book_id, "reason": str(reason)[:300]})
    now = time.time()
    con.execute(
        "INSERT OR IGNORE INTO tasks "
        "(lang, book_id, source, fann, priority, task_type, payload, created_at, available_at, max_attempts) "
        "VALUES (?, ?, 'index', 'search', ?, 'index', ?, ?, ?, 5)",
        (lang, synthetic_id, int(priority), payload, now, now),
    )
    # Re-arm finished index tasks: the book's text has changed since.
    con.execute(
        "UPDATE tasks SET status='queued', attempts=0, worker_id=NULL, lease_until=NULL, "
        "available_at=?, finished_at=NULL, error=NULL, result=NULL "
        "WHERE lang=? AND book_id=? AND status IN ('done','failed','skipped')",
        (now, lang, synthetic_id),
    )
    con.commit()
    return synthetic_id


def recover_expired(con: sqlite3.Connection, now: Optional[float] = None) -> Dict[str, int]:
    """Move expired leases back to queued or failed (when attempts are exhausted)."""
    now = time.time() if now is None else now
    failed = con.execute(
        "UPDATE tasks SET status='failed', finished_at=?, lease_until=NULL, "
        "error='lease_expired_max_attempts' "
        "WHERE status='leased' AND lease_until IS NOT NULL AND lease_until <= ? "
        "AND attempts >= max_attempts",
        (now, now),
    ).rowcount
    requeued = con.execute(
        "UPDATE tasks SET status='queued', worker_id=NULL, lease_until=NULL, "
        "available_at=?, error='lease_expired' "
        "WHERE status='leased' AND lease_until IS NOT NULL AND lease_until <= ? "
        "AND attempts < max_attempts",
        (now, now),
    ).rowcount
    return {"requeued": requeued, "failed": failed}


def _next_task(
    con: sqlite3.Connection,
    now: float,
    max_per_source: int,
    source_limits: Dict[str, int],
    allowed_types: Optional[List[str]],
    same_type_source_limit: bool,
    min_priority: Optional[int] = None,
) -> Optional[sqlite3.Row]:
    """The task to lease next: highest priority whose source has a free slot."""
    kind = "COALESCE(task_type,'book')" if same_type_source_limit else "''"
    where, params = "status='queued' AND (available_at IS NULL OR available_at <= ?)", [now]
    for source, task_type, active in con.execute(
        f"SELECT COALESCE(source,''), {kind}, COUNT(*) FROM tasks WHERE status='leased' AND lease_until > ? GROUP BY 1, 2",
        (now,),
    ).fetchall():
        if active >= source_limits.get(source, max_per_source):
            where += f" AND NOT (COALESCE(source,'') = ? AND {kind} = ?)"
            params += [source, task_type]
    if allowed_types:
        where += f" AND COALESCE(task_type,'book') IN ({','.join('?' for _ in allowed_types)})"
        params += allowed_types
    if min_priority is not None:
        where += " AND priority >= ?"
        params.append(min_priority)
    return con.execute(
        "SELECT id, lang, book_id, source, fann, priority, task_type, payload, attempts, max_attempts "
        f"FROM tasks INDEXED BY idx_tasks_ready WHERE {where} ORDER BY priority DESC, id LIMIT 1", params,
    ).fetchone()


def claim_task(
    con: sqlite3.Connection,
    worker_id: str,
    lease_seconds: int = 300,
    max_per_source: int = 2,
    now: Optional[float] = None,
    source_limits: Optional[Dict[str, int]] = None,
    allowed_types: Optional[List[str]] = None,
    same_type_source_limit: bool = False,
    min_priority: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Atomically lease one queued task, respecting per-source concurrency."""
    now = time.time() if now is None else now
    wanted = (now, max_per_source, source_limits or {}, allowed_types, same_type_source_limit, min_priority)
    # Idle workers poll every second: look first, and take the write lock only when there is work.
    expired = con.execute("SELECT 1 FROM tasks WHERE status='leased' AND lease_until <= ? LIMIT 1", (now,)).fetchone()
    if expired is None and _next_task(con, *wanted) is None:
        return None
    try:
        con.execute("BEGIN IMMEDIATE")
        recover_expired(con, now)
        row = _next_task(con, *wanted)
        if row is None:
            con.commit()
            return None
        lease_until = now + lease_seconds
        con.execute(
            "UPDATE tasks SET status='leased', worker_id=?, lease_until=?, last_heartbeat=?, "
            "started_at=COALESCE(started_at, ?), attempts=attempts+1, error=NULL WHERE id=?",
            (worker_id, lease_until, now, now, row["id"]),
        )
        con.commit()
        out = dict(row)
        out["attempts"] += 1
        out["lease_until"] = lease_until
        return out
    except Exception:
        try:
            con.rollback()
        except Exception:
            pass
        raise


def heartbeat_task(con: sqlite3.Connection, task_id: int, worker_id: str, lease_seconds: int = 300) -> int:
    now = time.time()
    cur = con.execute(
        "UPDATE tasks SET lease_until=?, last_heartbeat=? "
        "WHERE id=? AND worker_id=? AND status='leased'",
        (now + lease_seconds, now, task_id, worker_id),
    )
    con.commit()
    return cur.rowcount


def complete_task(
    con: sqlite3.Connection,
    task_id: int,
    worker_id: str,
    status: str,
    result: str = "",
) -> int:
    if status not in ("done", "skipped", "failed"):
        raise ValueError(f"invalid terminal status: {status}")
    now = time.time()
    cur = con.execute(
        "UPDATE tasks SET status=?, finished_at=?, result=?, error=NULL, "
        "lease_until=NULL, last_heartbeat=? "
        "WHERE id=? AND worker_id=? AND status='leased'",
        (status, now, str(result)[:1000], now, task_id, worker_id),
    )
    con.commit()
    return cur.rowcount


def requeue_task(
    con: sqlite3.Connection,
    task_id: int,
    worker_id: str,
    error: str,
    delay_seconds: float = 60.0,
) -> Optional[str]:
    """Requeue a failed attempt with backoff, or mark failed once attempts exhausted."""
    row = con.execute(
        "SELECT attempts, max_attempts FROM tasks WHERE id=? AND worker_id=? AND status='leased'",
        (task_id, worker_id),
    ).fetchone()
    if row is None:
        return None
    now = time.time()
    err = str(error)[:1000]
    if row["attempts"] >= row["max_attempts"]:
        con.execute(
            "UPDATE tasks SET status='failed', finished_at=?, error=?, lease_until=NULL "
            "WHERE id=? AND worker_id=? AND status='leased'",
            (now, err, task_id, worker_id),
        )
        new_status = "failed"
    else:
        con.execute(
            "UPDATE tasks SET status='queued', worker_id=NULL, lease_until=NULL, "
            "available_at=?, error=?, last_heartbeat=? "
            "WHERE id=? AND worker_id=? AND status='leased'",
            (now + delay_seconds, err, now, task_id, worker_id),
        )
        new_status = "queued"
    con.commit()
    return new_status


def register_worker(
    con: sqlite3.Connection, worker_id: str, pid: int, hostname: str, now: Optional[float] = None
) -> None:
    now = time.time() if now is None else now
    # A worker that is starting holds nothing. Leases under its name are from a run that was
    # killed, and its heartbeat would renew them forever.
    con.execute("UPDATE tasks SET lease_until=? WHERE worker_id=? AND status='leased'", (now, worker_id))
    recover_expired(con, now)
    con.execute(
        "INSERT INTO workers (worker_id, pid, hostname, started_at, heartbeat_at, status) "
        "VALUES (?, ?, ?, ?, ?, 'active') "
        "ON CONFLICT(worker_id) DO UPDATE SET pid=excluded.pid, hostname=excluded.hostname, "
        "started_at=excluded.started_at, heartbeat_at=excluded.heartbeat_at, "
        "current_task_id=NULL, current_book=NULL, status='active'",
        (worker_id, pid, hostname, now, now),
    )
    con.commit()


def worker_heartbeat(con: sqlite3.Connection, worker_id: str, lease_seconds: int = 300) -> None:
    """Report the worker alive and extend the lease of the task it is working on.

    Other leases under its name belong to tasks whose result was never recorded; they
    must expire so that the tasks run again.
    """
    now = time.time()
    con.execute("UPDATE workers SET heartbeat_at=? WHERE worker_id=?", (now, worker_id))
    con.execute(
        "UPDATE tasks SET lease_until=?, last_heartbeat=? "
        "WHERE worker_id=? AND status='leased' AND id=(SELECT current_task_id FROM workers WHERE worker_id=?)",
        (now + lease_seconds, now, worker_id, worker_id),
    )
    con.commit()


def worker_set_task(
    con: sqlite3.Connection, worker_id: str, task_id: int, book_label: str
) -> None:
    con.execute(
        "UPDATE workers SET current_task_id=?, current_book=?, heartbeat_at=? WHERE worker_id=?",
        (task_id, book_label[:200], time.time(), worker_id),
    )
    con.commit()


def worker_clear_task(
    con: sqlite3.Connection,
    worker_id: str,
    inc_done: int = 0,
    inc_failed: int = 0,
    inc_skipped: int = 0,
) -> None:
    con.execute(
        "UPDATE workers SET current_task_id=NULL, current_book=NULL, heartbeat_at=?, "
        "tasks_done=tasks_done+?, tasks_failed=tasks_failed+?, tasks_skipped=tasks_skipped+? "
        "WHERE worker_id=?",
        (time.time(), inc_done, inc_failed, inc_skipped, worker_id),
    )
    con.commit()


def worker_stop(con: sqlite3.Connection, worker_id: str) -> None:
    con.execute(
        "UPDATE workers SET status='stopped', current_task_id=NULL, current_book=NULL, "
        "heartbeat_at=? WHERE worker_id=?",
        (time.time(), worker_id),
    )
    con.commit()


def _percentile(values: List[float], p: float) -> Optional[float]:
    if not values:
        return None
    vals = sorted(values)
    idx = min(len(vals) - 1, max(0, math.ceil(p * len(vals)) - 1))
    return vals[idx]


def _latency_summary(values: List[float]) -> Dict[str, Optional[float]]:
    if not values:
        return {"count": 0, "avg": None, "p50": None, "p95": None, "max": None}
    return {
        "count": len(values),
        "avg": round(sum(values) / len(values), 3),
        "p50": round(_percentile(values, 0.50) or 0.0, 3),
        "p95": round(_percentile(values, 0.95) or 0.0, 3),
        "max": round(max(values), 3),
    }


def queue_stats(con: sqlite3.Connection, now: Optional[float] = None) -> Dict[str, Any]:
    now = time.time() if now is None else now
    status_rows = con.execute("SELECT status, COUNT(*) n FROM tasks GROUP BY status").fetchall()
    counts = {"queued": 0, "leased": 0, "done": 0, "failed": 0, "skipped": 0}
    for row in status_rows:
        counts[row["status"]] = row["n"]
    active_leased = con.execute(
        "SELECT COUNT(*) FROM tasks WHERE status='leased' AND lease_until > ?", (now,)
    ).fetchone()[0]
    expired_leased = max(0, counts["leased"] - active_leased)

    qrow = con.execute(
        "SELECT COUNT(*) n, MIN(created_at) oldest, MAX(created_at) newest, AVG(created_at) avg_created "
        "FROM tasks WHERE status='queued'"
    ).fetchone()
    oldest_age = round(now - qrow["oldest"], 3) if qrow["oldest"] else 0.0
    avg_queue_age = round(now - qrow["avg_created"], 3) if qrow["avg_created"] else 0.0

    # Latencies over recently finished tasks (default 1h completion window).
    latency_rows = con.execute(
        "SELECT created_at, started_at, finished_at, status FROM tasks "
        "WHERE finished_at IS NOT NULL AND finished_at >= ?",
        (now - 3600,),
    ).fetchall()
    e2e: List[float] = []
    waits: List[float] = []
    runtimes: List[float] = []
    for r in latency_rows:
        if r["finished_at"] is None or r["created_at"] is None:
            continue
        if r["status"] == "done":
            e2e.append(max(0.0, r["finished_at"] - r["created_at"]))
        if r["started_at"] is not None:
            waits.append(max(0.0, r["started_at"] - r["created_at"]))
            runtimes.append(max(0.0, r["finished_at"] - r["started_at"]))

    throughput: Dict[str, Dict[str, int]] = {}
    for label, window in (("last_1m", 60), ("last_5m", 300), ("last_15m", 900), ("last_1h", 3600)):
        rows = con.execute(
            "SELECT status, COUNT(*) n FROM tasks WHERE finished_at >= ? GROUP BY status",
            (now - window,),
        ).fetchall()
        bucket = {"done": 0, "skipped": 0, "failed": 0, "total": 0}
        for r in rows:
            if r["status"] in bucket:
                bucket[r["status"]] = r["n"]
            bucket["total"] += r["n"]
        throughput[label] = bucket

    per_source: Dict[str, Dict[str, int]] = {}
    for r in con.execute(
        "SELECT COALESCE(source,'') source, status, COUNT(*) n FROM tasks GROUP BY source, status"
    ).fetchall():
        b = per_source.setdefault(r["source"], {
            "queued": 0, "leased": 0, "done": 0, "failed": 0, "skipped": 0, "active": 0,
        })
        b[r["status"]] = r["n"]
    for r in con.execute(
        "SELECT COALESCE(source,'') source, COUNT(*) n FROM tasks "
        "WHERE status='leased' AND lease_until > ? GROUP BY source",
        (now,),
    ).fetchall():
        per_source.setdefault(r["source"], {}).setdefault("active", 0)
        per_source[r["source"]]["active"] = r["n"]

    per_type: Dict[str, Dict[str, int]] = {}
    for r in con.execute(
        "SELECT COALESCE(task_type,'book') task_type, status, COUNT(*) n FROM tasks GROUP BY task_type, status"
    ).fetchall():
        b = per_type.setdefault(r["task_type"], {"queued": 0, "leased": 0, "done": 0, "failed": 0, "skipped": 0})
        b[r["status"]] = r["n"]

    per_lang: Dict[str, Dict[str, int]] = {}
    for r in con.execute(
        "SELECT lang, status, COUNT(*) n FROM tasks GROUP BY lang, status"
    ).fetchall():
        b = per_lang.setdefault(r["lang"], {"queued": 0, "leased": 0, "done": 0, "failed": 0, "skipped": 0})
        b[r["status"]] = r["n"]

    workers = []
    active_workers = 0
    working_workers = 0
    stale_after = 120
    for r in con.execute("SELECT * FROM workers ORDER BY worker_id").fetchall():
        age = round(now - (r["heartbeat_at"] or 0), 1)
        is_active = r["status"] == "active" and age < stale_after
        if is_active:
            active_workers += 1
            if r["current_task_id"]:
                working_workers += 1
        workers.append({
            "worker_id": r["worker_id"],
            "pid": r["pid"],
            "status": r["status"],
            "active": bool(is_active),
            "heartbeat_age_s": age,
            "current_task_id": r["current_task_id"],
            "current_book": r["current_book"],
            "tasks_done": r["tasks_done"],
            "tasks_failed": r["tasks_failed"],
            "tasks_skipped": r["tasks_skipped"],
        })

    recent_errors = [dict(r) for r in con.execute(
        "SELECT id, lang, book_id, source, attempts, max_attempts, status, error, result, "
        "COALESCE(finished_at, available_at, created_at) ts FROM tasks "
        "WHERE status='failed' OR (status='queued' AND error IS NOT NULL) "
        "ORDER BY ts DESC LIMIT 10"
    ).fetchall()]

    return {
        "generated_at": now,
        "counts": counts,
        "total_tasks": sum(counts.values()),
        "queue_depth": counts["queued"],
        "active_leases": active_leased,
        "expired_leases": expired_leased,
        "oldest_queued_age_s": oldest_age,
        "avg_queued_age_s": avg_queue_age,
        "latency_seconds": {
            "done_end_to_end": _latency_summary(e2e),
            "queue_wait": _latency_summary(waits),
            "run_time": _latency_summary(runtimes),
            "window_seconds": 3600,
        },
        "throughput": throughput,
        "per_source": per_source,
        "per_lang": per_lang,
        "per_type": per_type,
        "workers": {
            "total": len(workers),
            "active": active_workers,
            "working": working_workers,
            "idle": max(0, active_workers - working_workers),
            "details": workers,
        },
        "recent_errors": recent_errors,
    }


def prometheus_lines(stats: Dict[str, Any]) -> str:
    lines: List[str] = []
    c = stats["counts"]
    for status in ("queued", "leased", "done", "failed", "skipped"):
        lines.append(f'maktaba_queue_tasks{{status="{status}"}} {c.get(status, 0)}')
    lines.append(f"maktaba_queue_active_leases {stats['active_leases']}")
    lines.append(f"maktaba_queue_expired_leases {stats['expired_leases']}")
    lines.append(f"maktaba_queue_oldest_queued_age_seconds {stats['oldest_queued_age_s']}")
    lines.append(f"maktaba_queue_avg_queued_age_seconds {stats['avg_queued_age_s']}")
    lines.append(f"maktaba_queue_workers_active {stats['workers']['active']}")
    lines.append(f"maktaba_queue_workers_working {stats['workers']['working']}")
    lines.append(f"maktaba_queue_workers_total {stats['workers']['total']}")
    for window, bucket in stats["throughput"].items():
        lines.append(f'maktaba_queue_throughput_tasks{{window="{window}",result="done"}} {bucket["done"]}')
        lines.append(f'maktaba_queue_throughput_tasks{{window="{window}",result="skipped"}} {bucket["skipped"]}')
        lines.append(f'maktaba_queue_throughput_tasks{{window="{window}",result="failed"}} {bucket["failed"]}')
    for metric, summary in (
        ("e2e", stats["latency_seconds"]["done_end_to_end"]),
        ("wait", stats["latency_seconds"]["queue_wait"]),
        ("run", stats["latency_seconds"]["run_time"]),
    ):
        for q in ("p50", "p95"):
            val = summary.get(q)
            if val is not None:
                lines.append(f'maktaba_queue_latency_seconds{{kind="{metric}",quantile="{q.lstrip("p")[0]}.{q.lstrip("p")[1:]}"}} {val}')
    for source, b in sorted(stats["per_source"].items()):
        s = source.replace('"', '\\"')
        for status in ("queued", "leased", "done", "skipped", "failed", "active"):
            lines.append(f'maktaba_queue_source_tasks{{source="{s}",status="{status}"}} {b.get(status, 0)}')
    for task_type, b in sorted(stats.get("per_type", {}).items()):
        t = task_type.replace('"', '\\"')
        for status in ("queued", "leased", "done", "skipped", "failed"):
            lines.append(f'maktaba_queue_type_tasks{{type="{t}",status="{status}"}} {b.get(status, 0)}')
    return "\n".join(lines) + "\n"


def format_stats_text(stats: Dict[str, Any]) -> str:
    c = stats["counts"]
    lat = stats["latency_seconds"]
    return (
        f"queue depth={c['queued']} leased={c['leased']} active={stats['active_leases']} "
        f"done={c['done']} skipped={c['skipped']} failed={c['failed']} "
        f"oldest={stats['oldest_queued_age_s']:.1f}s "
        f"workers={stats['workers']['active']} (working={stats['workers']['working']}) "
        f"done_1m={stats['throughput']['last_1m']['done']} "
        f"skip_1m={stats['throughput']['last_1m']['skipped']} "
        f"fail_1m={stats['throughput']['last_1m']['failed']} "
        f"e2e_p50={lat['done_end_to_end']['p50']} e2e_p95={lat['done_end_to_end']['p95']}"
    )
