#!/usr/bin/env python3
"""Wait for the hadith OCR queue chains to finish, then sync those books to DreamHost.

Run on the AWS host that owns /data/maktaba/library.sqlite and queue.sqlite.
Uses SSH_ASKPASS (or an SSH key) for DreamHost; no credential is embedded here.
"""
from __future__ import annotations

import gzip
import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

TARGET_IDS = [
    "alahazratnetwork:25934", "alahazratnetwork:29359", "alahazratnetwork:32933",
    "alahazratnetwork:32957", "alahazratnetwork:33043", "alahazratnetwork:33211",
    "alahazratnetwork:27296", "alahazratnetwork:28758", "alahazratnetwork:28763",
    "alahazratnetwork:28767", "alahazratnetwork:28780", "alahazratnetwork:28784",
    "alahazratnetwork:28786", "alahazratnetwork:28793", "alahazratnetwork:28797",
    "alahazratnetwork:28925", "alahazratnetwork:28931", "alahazratnetwork:28936",
    "alahazratnetwork:28948", "alahazratnetwork:28952", "alahazratnetwork:32767",
]
LIB = "/data/maktaba/library.sqlite"
QUEUE = "/data/maktaba/queue.sqlite"
HOST = "wp_n7efp3@dp-69043026b6.dreamhostps.com"


def pending_by_book() -> dict[str, list[dict]]:
    q = sqlite3.connect(QUEUE, timeout=30)
    q.row_factory = sqlite3.Row
    out: dict[str, list[dict]] = {}
    for bid in TARGET_IDS:
        rows = q.execute(
            "SELECT id, book_id, status FROM tasks WHERE task_type='ocr' AND book_id LIKE ? "
            "AND status IN ('queued','leased','failed')", (f"%{bid}%",)).fetchall()
        out[bid] = [dict(r) for r in rows]
    q.close()
    return out


REQUEUE_STATE = "/data/maktaba/.hadith_requeue_once.json"
_TRANSIENT_MARKERS = ("timeout", "timed out", "database is locked", "http 429", "http 50", "http 502", "http 503", "http 504", "urlerror", "connection reset")


def requeue_failed(requeued: set[int]) -> int:
    """Requeue transient failed hadith OCR tasks at most once across all watcher runs.

    Previously this re-ran every 2 minutes and requeued permanent length-truncation
    failures over and over, burning OpenRouter credits on the same pages.
    """
    import json
    try:
        with open(REQUEUE_STATE, encoding="utf-8") as fh:
            seen = set(int(x) for x in json.load(fh))
    except Exception:
        seen = set()
    q = sqlite3.connect(QUEUE, timeout=30)
    q.row_factory = sqlite3.Row
    n = 0
    now = time.time()
    for bid in TARGET_IDS:
        for r in q.execute(
                "SELECT id, error FROM tasks WHERE task_type='ocr' AND book_id LIKE ? "
                "AND status='failed'",
                (f"%{bid}%",)).fetchall():
            tid = int(r["id"])
            if tid in requeued or tid in seen:
                continue
            err = str(r["error"] or "").lower()
            if not any(marker in err for marker in _TRANSIENT_MARKERS):
                continue
            q.execute(
                "UPDATE tasks SET status='queued', attempts=0, worker_id=NULL, lease_until=NULL, "
                "available_at=?, finished_at=NULL, error=NULL, result=NULL WHERE id=? "
                "AND status='failed'",
                (now + 60, tid))
            seen.add(tid)
            requeued.add(tid)
            n += 1
            print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                  f"requeued transient failed OCR task {tid} ({bid})", flush=True)
    q.commit()
    q.close()
    try:
        tmp = REQUEUE_STATE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(sorted(seen)[-50000:], fh)
        os.replace(tmp, REQUEUE_STATE)
    except OSError:
        pass
    return n


def signature(bid: str) -> tuple | None:
    lib = sqlite3.connect(LIB, timeout=60)
    lib.row_factory = sqlite3.Row
    r = lib.execute("SELECT text_chars, page_count, ingested_at FROM library WHERE book_id=?", (bid,)).fetchone()
    pages = lib.execute(
        "SELECT COUNT(*) FROM library_pages WHERE lang=(SELECT lang FROM library WHERE book_id=?) AND book_id=?",
        (bid, bid)).fetchone()[0]
    lib.close()
    if r is None:
        return None
    return (int(r["text_chars"] or 0), int(r["page_count"] or 0), r["ingested_at"] or "", int(pages))


def sync(book_ids: list[str]) -> None:
    lib = sqlite3.connect(LIB, timeout=60)
    lib.row_factory = sqlite3.Row
    book_rows = []
    for bid in book_ids:
        r = lib.execute("SELECT * FROM library WHERE book_id=?", (bid,)).fetchone()
        if r:
            book_rows.append(dict(r))
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        with gzip.open(d / "library.jsonl.gz", "wt", encoding="utf-8") as fh:
            for r in book_rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        n_pages = 0
        with gzip.open(d / "library_pages.jsonl.gz", "wt", encoding="utf-8") as fh:
            for r in book_rows:
                for p in lib.execute(
                        "SELECT page_no, text FROM library_pages WHERE lang=? AND book_id=? ORDER BY page_no",
                        (r["lang"], r["book_id"])):
                    fh.write(json.dumps({"lang": r["lang"], "book_id": r["book_id"],
                                         "page_no": p["page_no"], "text": p["text"]}, ensure_ascii=False) + "\n")
                    n_pages += 1
        lib.close()
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as t:
            for name in ("library.jsonl.gz", "library_pages.jsonl.gz"):
                t.add(d / name, arcname=f"chat-ocr-sync/{name}")
        remote = (
            "mkdir -p ~/chat-ocr-sync && tar xzf - -C ~ && "
            "cd ~/alahazrat-chat && set -a && . ~/.config/alahazrat-chat/env && set +a && "
            "PYTHONPATH=/home/wp_n7efp3/chat-libs:/home/wp_n7efp3/alahazrat-chat:/home/wp_n7efp3/alahazrat-chat/app "
            "python3 scripts/apply_ocr_sync.py --dir /home/wp_n7efp3/chat-ocr-sync"
        )
        env = dict(os.environ)
        env.setdefault("SSH_ASKPASS", "/home/ec2-user/.config/alahazrat-chat/askpass.sh")
        env.setdefault("SSH_ASKPASS_REQUIRE", "force")
        env.setdefault("DISPLAY", ":0")
        r = subprocess.run(
            ["setsid", "-w", "ssh", "-o", "ConnectTimeout=20", "-o", "PreferredAuthentications=password,keyboard-interactive",
             "-o", "PubkeyAuthentication=no", HOST, remote],
            input=buf.getvalue(), env=env, capture_output=True, timeout=600)
        print("sync rc", r.returncode, "pages", n_pages, r.stdout.decode(errors="replace")[-1200:],
              r.stderr.decode(errors="replace")[-500:], flush=True)
        if r.returncode != 0:
            raise RuntimeError(f"remote apply_ocr_sync failed rc={r.returncode}")


SYNCED_STATE = "/data/maktaba/.hadith_synced_state.json"


def main() -> int:
    interval = int(os.environ.get("CHAT_OCR_SYNC_INTERVAL", "180"))
    synced: dict[str, tuple] = {}
    try:
        with open(SYNCED_STATE, encoding="utf-8") as fh:
            synced = {k: tuple(v) for k, v in json.load(fh).items() if k in TARGET_IDS and v}
    except Exception:
        synced = {}
    requeued: set[int] = set()
    done_logged = False
    while True:
        try:
            requeue_failed(requeued)
            pending = pending_by_book()
            ready: list[str] = []
            sigs: dict[str, tuple | None] = {}
            for bid in TARGET_IDS:
                sigs[bid] = signature(bid)
                sig = sigs[bid]
                complete = bool(sig and sig[1] > 0 and sig[3] >= sig[1])
                if not pending[bid] and complete and sig != synced.get(bid):
                    ready.append(bid)
            if ready:
                print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                      "syncing finished books:", ", ".join(ready), flush=True)
                sync(ready)
                for bid in ready:
                    if sigs[bid] is not None:
                        synced[bid] = sigs[bid]
                try:
                    tmp = SYNCED_STATE + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as fh:
                        json.dump(synced, fh)
                    os.replace(tmp, SYNCED_STATE)
                except OSError as exc:
                    print("state save warning:", exc, flush=True)
            pending_count = sum(1 for rows in pending.values() if rows)
            incomplete = sum(1 for bid, sig in sigs.items()
                             if not pending[bid] and not (sig and sig[1] > 0 and sig[3] >= sig[1]))
            now_str = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            if pending_count == 0 and incomplete == 0 and len(synced) == len(TARGET_IDS):
                if not done_logged:
                    print(now_str, f"all hadith books synced ({len(synced)}/{len(TARGET_IDS)}); continuing to watch for changes", flush=True)
                    done_logged = True
            else:
                done_logged = False
                print(now_str,
                      f"books pending: {pending_count}/{len(TARGET_IDS)}, synced: {len(synced)}/{len(TARGET_IDS)}"
                      + (f", incomplete: {incomplete}" if incomplete else ""),
                      flush=True)
        except Exception as exc:
            print("watcher error:", type(exc).__name__, exc, flush=True)
        time.sleep(interval)


if __name__ == "__main__":
    raise SystemExit(main())
