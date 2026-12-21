#!/usr/bin/env python3
"""Self-healing watchdog for the Al-Maktaba catalog + ingestion swarm.

Checks systemd units, HTTP health endpoints, queue worker liveness, and disk space;
restarts failed/stale services; writes /data/maktaba/watchdog-state.json. Designed to
run as root via maktaba-watchdog.timer every 60s, or manually (sudo) as a skill/plugin action.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

QUEUE_WORKERS = [f"maktaba-queue-worker@{i}.service" for i in range(1, 13)]
OCR_WORKERS = [f"maktaba-ocr-worker@{i}.service" for i in range(1, 5)]
CORE_UNITS = [
    "agentfs.service",
    "meilisearch.service",
    "maktaba-catalog.service",
    "maktaba-queue-producer.service",
    "maktaba-queue-monitor.service",
    "maktaba-recovery.service",
    "sync-dotfiles.timer",
]
ALL_UNITS = CORE_UNITS + QUEUE_WORKERS + OCR_WORKERS
STATE_FILE = Path("/data/maktaba/watchdog-state.json")
QUEUE_STATS_FILE = Path("/data/maktaba/queue-stats.json")


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"{ts} [watchdog] {msg}", flush=True)


def systemctl(args: List[str], timeout: float = 20.0) -> subprocess.CompletedProcess:
    cmd = ["systemctl"] if os.geteuid() == 0 else ["sudo", "-n", "systemctl"]
    return subprocess.run(cmd + args, capture_output=True, text=True, timeout=timeout)


def is_active(unit: str) -> bool:
    try:
        return systemctl(["is-active", unit]).returncode == 0
    except Exception:
        return False


def restart_unit(unit: str) -> bool:
    try:
        systemctl(["reset-failed", unit], timeout=10)
        proc = systemctl(["restart", unit], timeout=35)
        if proc.returncode != 0:
            log(f"restart failed {unit}: {proc.stderr.strip()[:200]}")
        return proc.returncode == 0
    except Exception as exc:
        log(f"restart exception {unit}: {type(exc).__name__}: {exc}")
        return False


def http_json(url: str, timeout: float = 3.0) -> Dict[str, Any]:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "MaktabaWatchdog/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"ok": True, "data": json.loads(resp.read(1_000_000).decode("utf-8"))}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def load_queue_stats() -> Dict[str, Any]:
    try:
        return json.loads(QUEUE_STATS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_state(state: Dict[str, Any]) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(STATE_FILE)
    except OSError as exc:
        log(f"state write failed: {exc}")


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check-only", action="store_true", help="report only; do not restart anything")
    parser.add_argument("--json", action="store_true", help="print final state JSON to stdout")
    parser.add_argument("--quiet", action="store_true", help="only log restarts/warnings")
    args = parser.parse_args(argv)

    restarts: List[str] = []
    warnings: List[str] = []

    def ensure(unit: str, reason: str) -> None:
        if is_active(unit):
            return
        warnings.append(f"unit inactive: {unit} ({reason})")
        if args.check_only:
            return
        log(f"RESTART {unit}: {reason}")
        if restart_unit(unit):
            restarts.append(unit)
            if is_active(unit):
                warnings[-1] += " -> restarted"
            else:
                warnings[-1] += " -> restart did not become active"
        else:
            warnings[-1] += " -> restart failed"

    # 1) systemd units
    for unit in ALL_UNITS:
        ensure(unit, "systemd not active")

    # 2) HTTP health endpoints (catalog + queue monitor)
    cat_health = http_json("http://127.0.0.1:8080/api/health")
    if not cat_health.get("ok"):
        warnings.append(f"catalog health failed: {cat_health.get('error')}")
        if not args.check_only:
            log("RESTART maktaba-catalog.service: health endpoint failed")
            if restart_unit("maktaba-catalog.service"):
                restarts.append("maktaba-catalog.service")
    mon_health = http_json("http://127.0.0.1:8091/health")
    if not mon_health.get("ok"):
        warnings.append(f"queue monitor health failed: {mon_health.get('error')}")
        if not args.check_only:
            log("RESTART maktaba-queue-monitor.service: health endpoint failed")
            if restart_unit("maktaba-queue-monitor.service"):
                restarts.append("maktaba-queue-monitor.service")

    # 3) Queue liveness / worker sanity
    stats = load_queue_stats()
    if not stats:
        q = http_json("http://127.0.0.1:8091/stats")
        stats = q.get("data", {}) if q.get("ok") else {}
    counts = stats.get("counts", {})
    workers = stats.get("workers", {})
    queue_depth = int(counts.get("queued", 0))
    active_workers = int(workers.get("active", 0))
    if queue_depth > 0 and active_workers == 0 and not args.check_only:
        log(f"RESTART workers: queue_depth={queue_depth} but active_workers=0")
        for unit in QUEUE_WORKERS:
            if not is_active(unit):
                if restart_unit(unit):
                    restarts.append(unit)
    elif queue_depth > 0 and active_workers == 0:
        warnings.append(f"queue_depth={queue_depth} but no active workers")

    # 4) Disk space
    try:
        usage = shutil.disk_usage("/data")
        free_gb = usage.free / 1e9
        if free_gb < 2.0:
            warnings.append(f"low /data free space: {free_gb:.2f} GB")
    except OSError as exc:
        warnings.append(f"disk check failed: {exc}")

    # 5) Re-check after a short settle window when restarts happened.
    if restarts and not args.check_only:
        time.sleep(3.0)
    units_after = {u: is_active(u) for u in ALL_UNITS}
    unhealthy = [u for u, ok in units_after.items() if not ok]
    queue_after = load_queue_stats()
    if not queue_after:
        q = http_json("http://127.0.0.1:8091/stats")
        queue_after = q.get("data", {}) if q.get("ok") else {}

    state: Dict[str, Any] = {
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "ok": not unhealthy and not (args.check_only and warnings),
        "restarts": restarts,
        "warnings": warnings,
        "unhealthy_units": unhealthy,
        "units": units_after,
        "http": {"catalog": cat_health.get("ok", False), "monitor": mon_health.get("ok", False)},
        "queue": {
            "counts": queue_after.get("counts", {}),
            "workers": queue_after.get("workers", {}).get("active"),
            "working": queue_after.get("workers", {}).get("working"),
            "oldest_queued_age_s": queue_after.get("oldest_queued_age_s"),
        },
    }
    write_state(state)
    if args.json:
        print(json.dumps(state, ensure_ascii=False, indent=1))
    elif not args.quiet:
        log(f"OK={state['ok']} restarts={restarts} warnings={warnings} unhealthy={unhealthy} "
            f"queue_depth={queue_after.get('counts', {}).get('queued')} workers={queue_after.get('workers', {}).get('active')}")
    return 0 if state["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
