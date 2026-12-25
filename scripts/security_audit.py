#!/usr/bin/env python3
"""Recurring dependency/OS vulnerability audit report.

Checks OS packages with dnf security updates, scans Python packages through
OSV, records binary versions used by the public service, and writes a durable
report to agentfs memory.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import urllib.request
from pathlib import Path

OUT = Path("/data/agentfs/memory/security-audit-latest.md")


def run(cmd: list[str], timeout: int = 60) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except Exception as exc:
        return 1, f"{type(exc).__name__}: {exc}"


def main() -> int:
    lines = [f"# Security dependency audit — {dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}", ""]
    code, out = run(["sudo", "-n", "dnf", "check-update", "--security", "-q"], 120)
    lines += ["## OS security updates", "```", out[:4000] or "(none reported)", "```", ""]
    code, pj = run(["python3.12", "-m", "pip", "list", "--format=json"], 30)
    try:
        pkgs = json.loads(pj)
    except Exception:
        pkgs = []
    vulns = []
    if pkgs:
        queries = [{"package": {"name": p["name"], "ecosystem": "PyPI"}, "version": p["version"]} for p in pkgs]
        req = urllib.request.Request(
            "https://api.osv.dev/v1/querybatch",
            data=json.dumps({"queries": queries}).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            data = json.loads(urllib.request.urlopen(req, timeout=30).read())
            for pkg, res in zip(pkgs, data.get("results", [])):
                for v in res.get("vulns", []):
                    vulns.append((pkg["name"], pkg["version"], v.get("id", "")))
        except Exception as exc:
            lines += [f"OSV query failed: {exc}", ""]
    lines += [
        "## Python dependencies",
        f"- Packages scanned: {len(pkgs)}",
        f"- OSV findings: {len(vulns)}",
    ]
    for name, version, vuln_id in vulns:
        lines.append(f"- **{name} {version}** — {vuln_id}")
    lines += ["", "## Service binaries"]
    for label, cmd in (
        ("Python", ["python3.12", "--version"]),
        ("Meilisearch", ["/data/tools/meilisearch/meilisearch", "--version"]),
        ("cloudflared", ["cloudflared", "--version"]),
        ("Tailscale", ["tailscale", "version"]),
        ("omp-telegram", ["/home/ec2-user/tool/omp-telegram/omp-telegram", "--version"]),
        ("omp", ["/home/ec2-user/.local/bin/omp", "--version"]),
    ):
        _, out = run(cmd, 15)
        lines.append(f"- {label}: {out.splitlines()[0] if out else 'unknown'}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"ok": True, "report": str(OUT), "pip_vulns": len(vulns)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
