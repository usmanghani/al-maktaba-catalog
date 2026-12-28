#!/usr/bin/env python3.12
"""OpenRouter API-key budget monitor with daily Telegram notification.

Reads the key from /data/maktaba/secrets/openrouter.key, queries
https://openrouter.ai/api/v1/key, and reports:
  - budget left (limit_remaining / effective_budget.remaining_usd)
  - budget used today (usage_daily, UTC day)
  - total used on the key

Invoked by scripts/omp_housekeeping.py (omp-housekeeping.timer runs at
08:00/13:00/18:00/23:00 UTC). The daily message is sent on the 23:00 UTC run so
usage_daily covers the whole UTC day; if that run was missed, the next run sends
a catch-up message. State is kept in /data/maktaba/openrouter-budget-state.json.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

KEY_FILE = Path(os.environ.get("MAKTABA_OPENROUTER_KEY", "/data/maktaba/secrets/openrouter.key"))
TELEGRAM_ENV = Path(os.environ.get("OMP_TELEGRAM_ENV", "/home/ec2-user/.config/omp-telegram.env"))
STATE_FILE = Path(os.environ.get("MAKTABA_BUDGET_STATE", "/data/maktaba/openrouter-budget-state.json"))
API_URL = "https://openrouter.ai/api/v1/key"


def fetch_budget() -> Dict[str, Any]:
    key = KEY_FILE.read_text(encoding="utf-8").strip()
    if not key:
        raise RuntimeError(f"empty OpenRouter key file: {KEY_FILE}")
    request = urllib.request.Request(API_URL, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8", "replace"))
    data = payload.get("data", payload) if isinstance(payload, dict) else {}
    if not isinstance(data, dict):
        raise RuntimeError("unexpected OpenRouter /key response")
    effective = data.get("effective_budget") or {}
    budgets = data.get("budgets") or []
    first_budget = budgets[0] if budgets and isinstance(budgets[0], dict) else {}
    limit = data.get("limit")
    if limit is None:
        limit = effective.get("limit_usd", first_budget.get("limit_usd"))
    remaining = data.get("limit_remaining")
    if remaining is None:
        remaining = effective.get("remaining_usd", first_budget.get("remaining_usd"))
    total_used = data.get("usage")
    if total_used is None:
        total_used = effective.get("spend_usd")
    used_daily = data.get("usage_daily")
    if used_daily is None:
        used_daily = 0.0
    return {
        "limit": float(limit) if limit is not None else None,
        "remaining": float(remaining) if remaining is not None else None,
        "used_total": float(total_used) if total_used is not None else None,
        "used_daily": float(used_daily or 0.0),
        "checked_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }


def money(value: Optional[float]) -> str:
    return "n/a" if value is None else f"${value:,.2f}"


def format_message(budget: Dict[str, Any], now: Optional[dt.datetime] = None) -> str:
    now = now or dt.datetime.now(dt.timezone.utc)
    lines = [f"OpenRouter budget — {now:%Y-%m-%d} (UTC)"]
    if budget.get("remaining") is None:
        lines.append("Budget left: n/a")
    elif budget.get("limit") is None:
        lines.append(f"Budget left: {money(budget['remaining'])}")
    else:
        lines.append(f"Budget left: {money(budget['remaining'])} of {money(budget['limit'])}")
    lines.append(f"Used today (since 00:00 UTC): {money(budget['used_daily'])}")
    if budget.get("used_total") is not None:
        lines.append(f"Total used on key: {money(budget['used_total'])}")
    return "\n".join(lines)


def _telegram_settings() -> tuple[str, str]:
    values: Dict[str, str] = {}
    for line in TELEGRAM_ENV.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    token = values.get("OMP_TELEGRAM_BOT_TOKEN", "")
    chat = values.get("OMP_TELEGRAM_ALLOWED_CHATS") or values.get("OMP_TELEGRAM_ALLOWED_USERS") or ""
    chat_id = chat.split(",")[0].strip()
    if not token or not chat_id:
        raise RuntimeError(f"missing Telegram token/chat in {TELEGRAM_ENV}")
    return token, chat_id


def send_telegram(text: str) -> None:
    token, chat_id = _telegram_settings()
    body = urllib.parse.urlencode({
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": "true",
    }).encode("utf-8")
    request = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body,
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.loads(response.read().decode("utf-8", "replace"))
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram sendMessage failed: {str(payload.get('description') or payload)[:200]}")


def read_state() -> Dict[str, Any]:
    try:
        value = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(state: Dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def daily_check(now: Optional[dt.datetime] = None, force: bool = False) -> Dict[str, Any]:
    """Send at most one daily summary; called by housekeeping on every run.

    Sends on the 23:00 UTC run (full-day usage_daily), or as a catch-up when no
    message has gone out for >26 hours. ``force`` sends immediately without
    touching the daily state markers (manual test).
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    state = read_state()
    today = now.date().isoformat()
    last_date = str(state.get("last_sent_date") or "")
    last_at = float(state.get("last_sent_at") or 0)
    due = force or (
        last_date != today and (
            now.hour >= 23 or (last_at and now.timestamp() - last_at > 26 * 3600)
        )
    )
    if not due:
        return {"sent": False, "reason": "already sent today" if last_date == today else "waiting for 23:00 UTC"}
    budget = fetch_budget()
    message = format_message(budget, now)
    send_telegram(message)
    if not force:
        write_state({
            "last_sent_date": today,
            "last_sent_at": now.timestamp(),
            "limit": budget.get("limit"),
            "remaining": budget.get("remaining"),
            "used_daily": budget.get("used_daily"),
            "used_total": budget.get("used_total"),
        })
    return {"sent": True, "message": message, "budget": budget}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="send a test notification now")
    parser.add_argument("--dry-run", action="store_true", help="print the message without sending")
    args = parser.parse_args()
    if args.dry_run:
        budget = fetch_budget()
        print(format_message(budget))
        return 0
    if args.once:
        result = daily_check(force=True)
    else:
        result = daily_check()
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("sent") or not result.get("error") else 1


if __name__ == "__main__":
    raise SystemExit(main())
