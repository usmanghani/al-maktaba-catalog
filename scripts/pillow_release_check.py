#!/usr/bin/env python3
"""Report whether a Pillow release fixes CVE-2026-137940, and when one is planned.

Run by omp-pillow-check.timer on a few fixed dates around the planned 13.1.0
release. The report goes to the owner's mailbox; nothing is installed.
Delete this script and its units once Pillow has been upgraded.
"""
from __future__ import annotations

import datetime as dt
import json
import urllib.request
from importlib.metadata import version
from pathlib import Path
from typing import Any

MAILBOX = Path("/data/agentfs/mailbox/usmanghani")
ADVISORY = "CVE-2026-137940"
GITHUB = "https://api.github.com/repos/python-pillow/Pillow"
RELEASE_ISSUE = 10276  # "Release Pillow 13.1.0 on January 2, 2027"


def fetch(url: str) -> Any:
    request = urllib.request.Request(url, headers={"User-Agent": "al-maktaba-catalog"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def report() -> tuple[str, str]:
    """(headline, details)"""
    installed = version("pillow")
    package = fetch("https://pypi.org/pypi/pillow/json")
    latest = package["info"]["version"]
    affected = any(ADVISORY in (v["id"], *v["aliases"]) for v in package["vulnerabilities"])
    issue = fetch(f"{GITHUB}/issues/{RELEASE_ISSUE}")
    comments = fetch(f"{GITHUB}/issues/{RELEASE_ISSUE}/comments?per_page=100")
    milestone = issue.get("milestone") or {}
    if affected:
        headline = f"Pillow: no fixed release yet (latest is {latest})"
    elif latest == installed:
        headline = f"Pillow {latest} is installed and fixes {ADVISORY}: this check can be removed"
    else:
        headline = f"Pillow {latest} is out and fixes {ADVISORY}: ready to upgrade"
    lines = [
        f"- Installed here: {installed}",
        f"- Latest on PyPI: {latest}",
        f"- Release ticket: [{issue['title']}]({issue['html_url']}) ({issue['state']})",
        f"- Milestone due: {(milestone.get('due_on') or 'not set')[:10]}",
        f"- Work left before release: {milestone.get('open_issues', 'unknown')} open item(s), counting the ticket itself",
    ]
    if comments:
        last = comments[-1]
        lines += ["", f"Latest comment on the ticket ({last['created_at'][:10]}, {last['user']['login']}):", "",
                  "> " + last["body"].strip()[:800].replace("\n", "\n> ")]
    return headline, "\n".join(lines)


def main() -> int:
    headline, details = report()
    now = dt.datetime.now(dt.timezone.utc)
    MAILBOX.mkdir(parents=True, exist_ok=True)
    path = MAILBOX / f"{now:%Y%m%dT%H%M%SZ}-pillow-release-check.md"
    path.write_text(f"---\nFrom: pillow-release-check\nTo: usmanghani\nTopic: {headline}\n---\n\n# {headline}\n\n{details}\n",
                    encoding="utf-8")
    print(headline, path, sep="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
