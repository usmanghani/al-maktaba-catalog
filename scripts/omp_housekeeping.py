#!/usr/bin/env python3
"""Scheduled housekeeping pulse for omp on the Al-Maktaba box.

Run by omp-housekeeping.timer a few times per day. It checks and can
auto-restart unhealthy core services, gathers queue/search/library metrics,
writes a durable report to agentfs memory, sends an agentfs mailbox update to
usmanghani asking for more work, and asks omp (headless, no tools) for a short
triage summary.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import socket
import sqlite3
import subprocess
import sys
import urllib.request
from pathlib import Path

REPO = Path("/data/work/al-maktaba-catalog")
AGENTFS = Path("/data/agentfs")
OMP_BIN = "/home/ec2-user/.local/bin/omp" if Path("/home/ec2-user/.local/bin/omp").is_file() else "omp"
REPORT_MEMORY = AGENTFS / "memory" / "omp-housekeeping-latest.md"
MAILBOX = AGENTFS / "mailbox" / "usmanghani"
QUEUE_DB = Path("/data/maktaba/queue.sqlite")
LIBRARY_DB = Path("/data/maktaba/library.sqlite")
CORE_SERVICES = [
    "maktaba-catalog.service",
    "maktaba-queue-producer.service",
    "maktaba-recovery.service",
]
TIMERS = ["maktaba-watchdog.timer", "maktaba-podcast.timer", "sync-dotfiles.timer"]


def run(cmd: list[str], timeout: int = 15) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, (proc.stdout + proc.stderr).strip()
    except Exception as exc:
        return 1, f"{type(exc).__name__}: {exc}"


def http_ok(url: str, timeout: float = 4.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def search_status() -> str:
    code, out = run([sys.executable, "-m", "maktaba.search", "--library-db", str(LIBRARY_DB), "status"], 60)
    if code != 0:
        return f"DOWN ({out[-200:]})"
    counts = json.loads(out)
    return f"{counts['indexed_books']:,} of {counts['library_books']:,} books current"


def svc_active(name: str) -> bool:
    code, out = run(["systemctl", "is-active", name], timeout=5)
    return code == 0 and out.strip() == "active"


def ensure_services(notes: list[str]) -> None:
    for name in CORE_SERVICES:
        if not svc_active(name):
            code, out = run(["sudo", "-n", "systemctl", "restart", name], timeout=30)
            notes.append(f"restarted {name}: rc={code}" + (f" {out[:160]}" if out else ""))
    for name in TIMERS:
        if not svc_active(name):
            code, out = run(["sudo", "-n", "systemctl", "start", name], timeout=15)
            notes.append(f"started {name}: rc={code}" + (f" {out[:160]}" if out else ""))


def queue_snapshot() -> dict:
    out: dict = {}
    if not QUEUE_DB.exists():
        return out
    try:
        con = sqlite3.connect(str(QUEUE_DB), timeout=10)
        out["status"] = dict(con.execute("SELECT status, COUNT(*) FROM tasks GROUP BY status"))
        out["top_failed_24h"] = [
            {"error": (r[0] or "")[:140], "count": r[1]}
            for r in con.execute(
                "SELECT error, COUNT(*) n FROM tasks WHERE status='failed' AND finished_at > ? "
                "GROUP BY error ORDER BY n DESC LIMIT 5",
                (dt.datetime.now(dt.timezone.utc).timestamp() - 86400,),
            )
        ]
        out["oldest_queued_age_s"] = con.execute(
            "SELECT CAST(MIN(created_at) AS INTEGER) FROM tasks WHERE status='queued'"
        ).fetchone()[0]
        con.close()
    except Exception as exc:
        out["error"] = str(exc)
    return out


def library_count() -> int:
    try:
        con = sqlite3.connect(f"file:{LIBRARY_DB}?mode=ro", uri=True, timeout=5)
        n = con.execute("SELECT COUNT(*) FROM library").fetchone()[0]
        con.close()
        return int(n)
    except Exception:
        return 0


def omp_triage(report: str) -> str:
    prompt = (
        "You are the scheduled housekeeping agent for this EC2 omp machine. "
        "Review the report below. In at most 8 short lines: state overall health, "
        "call out blockers, and propose 3 concrete next work items. End by asking "
        "the owner for any additional work they want queued.\n\n" + report
    )
    code, out = run(
        [
            OMP_BIN, "-p", "--no-tools", "--no-lsp", "--thinking", "off",
            "--max-time", "90", "--cwd", str(REPO), prompt,
        ],
        timeout=110,
    )
    if code == 0 and out.strip():
        return out.strip()
    return f"(omp headless triage failed rc={code}: {out[:300]})"


def main() -> int:
    now = dt.datetime.now(dt.timezone.utc)
    notes: list[str] = []
    ensure_services(notes)
    q = queue_snapshot()
    svc = {name: svc_active(name) for name in CORE_SERVICES}
    timers = {name: svc_active(name) for name in TIMERS}
    search = search_status()
    site_ok = http_ok("http://127.0.0.1:8080/api/health", 4)
    load = os.getloadavg()
    meminfo = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith(("MemTotal:", "MemAvailable:")):
                k, v = line.split(":", 1)
                meminfo[k] = v.strip()
    except OSError:
        pass
    df = run(["df", "-h", "/data"], 5)[1]
    df_root = run(["df", "-h", "/"], 5)[1]
    root_pct = 0
    try:
        for line in df_root.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 5:
                root_pct = int(parts[4].rstrip("%"))
                break
    except Exception:
        pass
    try:
        from openrouter_budget_monitor import daily_check
        budget_result = daily_check(now=now)
        budget_line = ("- OpenRouter budget monitor: " +
                       ("daily Telegram notification sent" if budget_result.get("sent")
                        else str(budget_result.get("reason") or "not due")))
    except Exception as exc:
        budget_line = f"- OpenRouter budget monitor error: {type(exc).__name__}: {exc}"
    report_lines = [
        f"# OMP housekeeping report — {now.strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        f"- Host: `{socket.gethostname()}`",
        budget_line,
        f"- Services: " + ", ".join(f"{k}={'active' if v else 'DOWN'}" for k, v in svc.items()),
        f"- Timers: " + ", ".join(f"{k}={'active' if v else 'inactive'}" for k, v in timers.items()),
        f"- Search index: {search}",
        f"- Catalog site: {'ok' if site_ok else 'DOWN'}",
        f"- Load (1/5/15m): {load[0]:.2f} / {load[1]:.2f} / {load[2]:.2f}",
        f"- Memory: " + ", ".join(f"{k} {v}" for k, v in meminfo.items()),
        f"- Library books: **{library_count():,}**",
        f"- Queue status: {q.get('status', {})}",
        f"- Top failed errors (24h): {q.get('top_failed_24h', [])}",
        f"- Old tasks created at (epoch): {q.get('oldest_queued_age_s')}",
    ]
    if notes:
        report_lines += ["", "## Auto-recovery actions"] + [f"- {n}" for n in notes]
    report_lines += ["", "## Disk (/data)", "```", df, "```"]
    report_lines += [f"- Disk (/) — usage **{root_pct}%**", "```", df_root, "```"]
    if root_pct >= 85:
        report_lines += ["", f"**WARNING: root disk is {root_pct}% full — see docs/MIGRATION_AND_DISK.md**"]
    report = "\n".join(report_lines) + "\n"
    triage = omp_triage(report)
    report += "\n## OMP triage & request for more work\n\n" + triage + "\n"
    REPORT_MEMORY.parent.mkdir(parents=True, exist_ok=True)
    REPORT_MEMORY.write_text(report, encoding="utf-8")
    MAILBOX.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    msg_id = secrets.token_hex(4)
    mail_path = MAILBOX / f"{stamp}-omp-housekeeping-{msg_id}-report-and-work-request.md"
    mail_path.write_text(
        "---\nFrom: omp-housekeeping\nTo: usmanghani\nHost: " + socket.gethostname() + "\n"
        "Topic: scheduled housekeeping report + request for more work\n---\n\n" + report,
        encoding="utf-8",
    )
    print(json.dumps({
        "ok": True,
        "report": str(REPORT_MEMORY),
        "mailbox": str(mail_path),
        "search": search,
        "site_ok": site_ok,
        "queue": q.get("status", {}),
        "actions": notes,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
