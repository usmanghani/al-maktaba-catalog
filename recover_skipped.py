#!/usr/bin/env python3
"""Recover skipped/failed Al-Maktaba ingestion tasks in bounded batches.

Groups handled:
  * exists       -> already in library; recorded as recovered_existing
  * too_large    -> new book task with payload max_mb (hard cap 200 MB)
  * drive        -> new book task using the Drive resolver; alternate work_key copy first
  * ocr          -> new chunked OCR task (page_chunk pages at a time; continues automatically)
  * archive_multi-> archive metadata resolver: single PDF -> book task with archive_pdf;
                    multi-PDF -> one archive_file task per (archive_item, filename)

Original skipped rows are never mutated.  Every recovery action is recorded in
queue.sqlite:recovery_links (and recovery_archive_files for deferred multi-file items)
so we can report recovered / pending / dead counts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import signal
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ingest_library import archive_pdf_files
from maktaba.queue_store import enqueue_tasks, init_queue

DEFAULT_QUEUE_DB = "/data/maktaba/queue.sqlite"
DEFAULT_CATALOG_DB = "/data/maktaba/catalog.sqlite"
DEFAULT_LIBRARY_DB = "/data/maktaba/library.sqlite"
MAX_HARD_MB = 200.0

RECOVERY_SCHEMA = """
CREATE TABLE IF NOT EXISTS recovery_links (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    original_task_id INTEGER NOT NULL,
    group_name TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    target_task_id INTEGER,
    target_lang TEXT,
    target_book_id TEXT,
    target_key TEXT NOT NULL DEFAULT '',
    original_result TEXT,
    note TEXT,
    payload TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(original_task_id, group_name, action, target_key)
);
CREATE INDEX IF NOT EXISTS idx_recovery_links_target ON recovery_links(target_task_id);
CREATE INDEX IF NOT EXISTS idx_recovery_links_group ON recovery_links(group_name, action);

CREATE TABLE IF NOT EXISTS recovery_archive_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    original_task_id INTEGER NOT NULL,
    archive_item TEXT NOT NULL,
    lang TEXT NOT NULL,
    filename TEXT NOT NULL,
    size INTEGER,
    pdf_url TEXT,
    txt_url TEXT,
    source TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    target_task_id INTEGER,
    note TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(original_task_id, filename)
);
CREATE INDEX IF NOT EXISTS idx_recovery_archive_files_status
    ON recovery_archive_files(status, id);
"""


def log(message: str) -> None:
    print(f"[recovery] {message}", flush=True)


def init_recovery(qcon: sqlite3.Connection) -> None:
    qcon.executescript(RECOVERY_SCHEMA)
    qcon.commit()


def parse_payload(task: Dict[str, Any]) -> Dict[str, Any]:
    try:
        value = json.loads(task.get("payload") or "{}")
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


def queue_pending(qcon: sqlite3.Connection) -> int:
    row = qcon.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('queued','leased')").fetchone()
    return int(row[0]) if row else 0


def library_has(lib_con: sqlite3.Connection, lang: str, book_id: str) -> bool:
    return lib_con.execute(
        "SELECT 1 FROM library WHERE lang=? AND book_id=? LIMIT 1", (lang, book_id)
    ).fetchone() is not None


def catalog_row(cat_con: sqlite3.Connection, lang: str, book_id: str) -> Optional[Dict[str, Any]]:
    row = cat_con.execute(
        "SELECT lang, book_id, title, author, fann, maslak, century, downloads, year, "
        "source, page, pdf, work_key FROM books WHERE lang=? AND book_id=?",
        (lang, book_id),
    ).fetchone()
    return dict(row) if row else None


def record_link(
    qcon: sqlite3.Connection,
    original_task_id: int,
    group_name: str,
    action: str,
    status: str,
    *,
    target_task_id: Optional[int] = None,
    target_lang: Optional[str] = None,
    target_book_id: Optional[str] = None,
    target_key: str = "",
    original_result: str = "",
    note: str = "",
    payload: Optional[Dict[str, Any]] = None,
) -> None:
    now = time.time()
    qcon.execute(
        "INSERT INTO recovery_links "
        "(original_task_id, group_name, action, status, target_task_id, target_lang, "
        " target_book_id, target_key, original_result, note, payload, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(original_task_id, group_name, action, target_key) DO UPDATE SET "
        " status=excluded.status, target_task_id=COALESCE(excluded.target_task_id, recovery_links.target_task_id), "
        " target_lang=COALESCE(excluded.target_lang, recovery_links.target_lang), "
        " target_book_id=COALESCE(excluded.target_book_id, recovery_links.target_book_id), "
        " note=excluded.note, updated_at=excluded.updated_at",
        (
            original_task_id, group_name, action, status, target_task_id, target_lang,
            target_book_id, target_key, str(original_result or "")[:500], str(note or "")[:500],
            json.dumps(payload, ensure_ascii=False) if payload is not None else None, now, now,
        ),
    )
    qcon.commit()


def has_link(qcon: sqlite3.Connection, original_task_id: int, group_name: str) -> bool:
    return qcon.execute(
        "SELECT 1 FROM recovery_links WHERE original_task_id=? AND group_name=? LIMIT 1",
        (original_task_id, group_name),
    ).fetchone() is not None


def enqueue_with_provenance(
    qcon: sqlite3.Connection,
    candidate: Dict[str, Any],
    original: Dict[str, Any],
    group_name: str,
    action: str,
    target_key: str,
    note: str = "",
) -> Tuple[int, Optional[int], str]:
    inserted = enqueue_tasks(qcon, [candidate])
    row = qcon.execute(
        "SELECT id, status FROM tasks WHERE lang=? AND book_id=?",
        (candidate["lang"], candidate["book_id"]),
    ).fetchone()
    target_id = int(row["id"]) if row else None
    target_status = row["status"] if row else "missing"
    record_link(
        qcon, original["id"], group_name, action, target_status,
        target_task_id=target_id, target_lang=candidate["lang"],
        target_book_id=candidate["book_id"], target_key=target_key,
        original_result=original.get("result") or original.get("error") or "",
        note=note or f"new task inserted={inserted}",
        payload=candidate.get("payload") if isinstance(candidate.get("payload"), dict) else None,
    )
    return inserted, target_id, target_status


def recover_exists(qcon: sqlite3.Connection, *, dry_run: bool = False) -> Dict[str, int]:
    rows = qcon.execute(
        "SELECT * FROM tasks WHERE status='skipped' AND result LIKE 'skip:exists%' ORDER BY id"
    ).fetchall()
    stats = {"exists_total": len(rows), "marked": 0}
    for row in rows:
        t = dict(row)
        if has_link(qcon, t["id"], "exists"):
            continue
        if dry_run:
            stats["marked"] += 1
            continue
        record_link(
            qcon, t["id"], "exists", "already_in_library", "recovered_existing",
            target_lang=t["lang"], target_book_id=t["book_id"],
            target_key=f"{t['lang']}:{t['book_id']}",
            original_result=t.get("result") or "", note="skip:exists already in library",
        )
        stats["marked"] += 1
    return stats


def recover_too_large(
    qcon: sqlite3.Connection,
    cat_con: sqlite3.Connection,
    lib_con: sqlite3.Connection,
    *,
    limit: int = 50,
    max_mb: float = 150.0,
    max_queue_depth: Optional[int] = None,
    dry_run: bool = False,
) -> Dict[str, int]:
    effective_mb = min(MAX_HARD_MB, max(20.0, float(max_mb)))
    rows = qcon.execute(
        "SELECT * FROM tasks WHERE status='skipped' AND COALESCE(task_type,'book')='book' "
        "AND book_id NOT LIKE '__recover__:%' "
        "AND result LIKE '%download:too_large%' ORDER BY id"
    ).fetchall()
    stats = {"candidates": len(rows), "enqueued": 0, "already_in_library": 0, "missing_catalog": 0}
    for row in rows:
        if stats["enqueued"] >= limit:
            break
        if max_queue_depth is not None and queue_pending(qcon) >= max_queue_depth:
            break
        t = dict(row)
        if has_link(qcon, t["id"], "too_large"):
            continue
        lang, bid = t["lang"], t["book_id"]
        if library_has(lib_con, lang, bid):
            record_link(qcon, t["id"], "too_large", "already_in_library", "recovered_existing",
                        target_lang=lang, target_book_id=bid, target_key=f"{lang}:{bid}",
                        original_result=t.get("result") or "")
            stats["already_in_library"] += 1
            continue
        cand = catalog_row(cat_con, lang, bid)
        if cand is None:
            record_link(qcon, t["id"], "too_large", "missing_catalog", "dead",
                        target_lang=lang, target_book_id=bid, target_key=f"{lang}:{bid}",
                        original_result=t.get("result") or "")
            stats["missing_catalog"] += 1
            continue
        if dry_run:
            stats["enqueued"] += 1
            continue
        payload = {
            "catalog_book_id": bid, "lang": lang, "max_mb": effective_mb,
            "recovery_of": t["id"], "recovery_group": "too_large",
        }
        task_candidate = {
            "lang": lang, "book_id": f"__recover__:large:{bid}", "source": t.get("source") or "",
            "fann": t.get("fann") or "other", "priority": int(t.get("priority") or 0),
            "task_type": "book", "payload": payload, "max_attempts": 2,
        }
        inserted, _, _ = enqueue_with_provenance(
            qcon, task_candidate, t, "too_large", "large_pdf_queued",
            f"{lang}:{bid}", note=f"max_mb={effective_mb}",
        )
        stats["enqueued"] += 1 if inserted else 0
    return stats


def find_alternate_copy(
    cat_con: sqlite3.Connection, lib_con: sqlite3.Connection, cand: Dict[str, Any]
) -> Optional[Dict[str, str]]:
    work_key = cand.get("work_key") or ""
    if not work_key:
        return None
    rows = cat_con.execute(
        "SELECT lang, book_id FROM books WHERE work_key=? AND NOT (lang=? AND book_id=?) LIMIT 100",
        (work_key, cand["lang"], cand["book_id"]),
    ).fetchall()
    for r in rows:
        if library_has(lib_con, r["lang"], r["book_id"]):
            return {"lang": r["lang"], "book_id": r["book_id"]}
    return None


def recover_drive(
    qcon: sqlite3.Connection,
    cat_con: sqlite3.Connection,
    lib_con: sqlite3.Connection,
    *,
    limit: int = 50,
    max_mb: float = 150.0,
    max_queue_depth: Optional[int] = None,
    dry_run: bool = False,
) -> Dict[str, int]:
    effective_mb = min(MAX_HARD_MB, max(20.0, float(max_mb)))
    rows = qcon.execute(
        "SELECT * FROM tasks WHERE COALESCE(task_type,'book')='book' "
        "AND book_id NOT LIKE '__recover__:%' AND ("
        " (status='skipped' AND (result LIKE '%download:html%' OR result LIKE '%html_response%' "
        "   OR result LIKE '%html_file%' OR result LIKE '%download:download_error%')) "
        " OR (status='failed' AND (error LIKE '%download_error%' OR error LIKE '%html%'))"
        ") ORDER BY id"
    ).fetchall()
    stats = {
        "candidates": len(rows), "enqueued": 0, "already_in_library": 0,
        "alternate_copy": 0, "missing_catalog": 0,
    }
    for row in rows:
        if stats["enqueued"] >= limit:
            break
        if max_queue_depth is not None and queue_pending(qcon) >= max_queue_depth:
            break
        t = dict(row)
        if has_link(qcon, t["id"], "drive"):
            continue
        lang, bid = t["lang"], t["book_id"]
        result_text = t.get("result") or t.get("error") or ""
        if library_has(lib_con, lang, bid):
            record_link(qcon, t["id"], "drive", "already_in_library", "recovered_existing",
                        target_lang=lang, target_book_id=bid, target_key=f"{lang}:{bid}",
                        original_result=result_text)
            stats["already_in_library"] += 1
            continue
        cand = catalog_row(cat_con, lang, bid)
        if cand is None:
            record_link(qcon, t["id"], "drive", "missing_catalog", "dead",
                        target_lang=lang, target_book_id=bid, target_key=f"{lang}:{bid}",
                        original_result=result_text)
            stats["missing_catalog"] += 1
            continue
        alt = find_alternate_copy(cat_con, lib_con, cand)
        if alt is not None:
            record_link(qcon, t["id"], "drive", "alternate_copy", "recovered_existing",
                        target_lang=alt["lang"], target_book_id=alt["book_id"],
                        target_key=f"{alt['lang']}:{alt['book_id']}",
                        original_result=result_text,
                        note=f"alternate work_key copy already in library: {alt['lang']}:{alt['book_id']}")
            stats["alternate_copy"] += 1
            continue
        if dry_run:
            stats["enqueued"] += 1
            continue
        payload = {
            "catalog_book_id": bid, "lang": lang, "max_mb": effective_mb,
            "recovery_of": t["id"], "recovery_group": "drive",
        }
        task_candidate = {
            "lang": lang, "book_id": f"__recover__:drive:{bid}", "source": t.get("source") or "",
            "fann": t.get("fann") or "other", "priority": int(t.get("priority") or 0),
            "task_type": "book", "payload": payload, "max_attempts": 2,
        }
        inserted, _, _ = enqueue_with_provenance(
            qcon, task_candidate, t, "drive", "drive_resolve_queued",
            f"{lang}:{bid}", note=f"result={result_text[:120]} max_mb={effective_mb}",
        )
        stats["enqueued"] += 1 if inserted else 0
    return stats


def _existing_ocr_task(
    qcon: sqlite3.Connection, lang: str, actual_book_id: str
) -> Optional[Dict[str, Any]]:
    prefix = f"__ocr__:{actual_book_id}"
    like = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "__p%"
    row = qcon.execute(
        "SELECT id, status, result FROM tasks WHERE lang=? AND task_type='ocr' "
        "AND (book_id=? OR book_id LIKE ? ESCAPE '\\') ORDER BY id DESC LIMIT 1",
        (lang, prefix, like),
    ).fetchone()
    return dict(row) if row else None


def recover_ocr(
    qcon: sqlite3.Connection,
    cat_con: sqlite3.Connection,
    lib_con: sqlite3.Connection,
    *,
    limit: int = 20,
    chunk_pages: int = 25,
    max_queue_depth: Optional[int] = None,
    dry_run: bool = False,
) -> Dict[str, int]:
    rows = qcon.execute(
        "SELECT * FROM tasks WHERE status='skipped' "
        "AND COALESCE(task_type,'book') IN ('book','archive_file') AND ("
        " result LIKE 'skip:no_text%' OR result LIKE 'skip:sparse_text%' "
        " OR result LIKE 'skip:repetitive_text%' OR result LIKE 'skip:non_devanagari_text%'"
        ") ORDER BY id"
    ).fetchall()
    items: List[Tuple[int, Dict[str, Any], Dict[str, Any], str, str, Dict[str, Any]]] = []
    for row in rows:
        t = dict(row)
        payload = parse_payload(t)
        cand = payload.get("candidate") if isinstance(payload.get("candidate"), dict) else None
        catalog_bid = payload.get("catalog_book_id") or t["book_id"]
        lang = t["lang"]
        if cand is not None:
            cand = dict(cand)
            cand.setdefault("lang", lang)
            actual_bid = cand.get("book_id") or catalog_bid
            cand["book_id"] = actual_bid
        else:
            cand = catalog_row(cat_con, lang, catalog_bid)
            if cand is None:
                continue
            actual_bid = cand["book_id"]
        if library_has(lib_con, lang, actual_bid):
            if not has_link(qcon, t["id"], "ocr"):
                record_link(qcon, t["id"], "ocr", "already_in_library", "recovered_existing",
                            target_lang=lang, target_book_id=actual_bid,
                            target_key=f"{lang}:{actual_bid}",
                            original_result=t.get("result") or "")
            continue
        existing = _existing_ocr_task(qcon, lang, actual_bid)
        if existing and existing["status"] in ("queued", "leased", "done"):
            continue
        downloads = int(cand.get("downloads") or 0)
        items.append((downloads, t, cand, actual_bid, lang, payload))
    items.sort(key=lambda x: (-x[0], x[1]["id"]))
    stats = {"candidates": len(items), "enqueued": 0, "already_in_library": 0, "existing_ocr": 0}
    for _, t, cand, actual_bid, lang, payload in items:
        if stats["enqueued"] >= limit:
            break
        if max_queue_depth is not None and queue_pending(qcon) >= max_queue_depth:
            break
        if has_link(qcon, t["id"], "ocr"):
            continue
        if library_has(lib_con, lang, actual_bid):
            record_link(qcon, t["id"], "ocr", "already_in_library", "recovered_existing",
                        target_lang=lang, target_book_id=actual_bid,
                        target_key=f"{lang}:{actual_bid}",
                        original_result=t.get("result") or "")
            stats["already_in_library"] += 1
            continue
        existing = _existing_ocr_task(qcon, lang, actual_bid)
        if existing and existing["status"] in ("queued", "leased"):
            record_link(qcon, t["id"], "ocr", "existing_ocr", existing["status"],
                        target_task_id=int(existing["id"]), target_lang=lang,
                        target_book_id=actual_bid, target_key=f"{lang}:{actual_bid}",
                        original_result=t.get("result") or "",
                        note=f"existing OCR task {existing['id']} is {existing['status']}")
            stats["existing_ocr"] += 1
            continue
        if dry_run:
            stats["enqueued"] += 1
            continue
        ocr_payload: Dict[str, Any] = {
            "catalog_book_id": actual_bid,
            "lang": lang,
            "page_start": 1,
            "page_chunk": int(chunk_pages),
            "max_mb": MAX_HARD_MB,
            "recovery_of": t["id"],
            "recovery_group": "ocr",
        }
        if isinstance(payload.get("candidate"), dict) or not catalog_row(cat_con, lang, actual_bid):
            ocr_payload["candidate"] = cand
        task_book_id = f"__ocr__:{actual_bid}"
        if existing and existing["status"] in ("skipped", "failed"):
            task_book_id = f"__ocr__:{actual_bid}__retry{t['id']}"
        task_candidate = {
            "lang": lang,
            "book_id": task_book_id,
            "source": t.get("source") or cand.get("source") or "",
            "fann": t.get("fann") or cand.get("fann") or "other",
            "priority": max(1500, int(t.get("priority") or 0)),
            "task_type": "ocr",
            "payload": ocr_payload,
            "max_attempts": 2,
        }
        inserted, _, _ = enqueue_with_provenance(
            qcon, task_candidate, t, "ocr", "ocr_queued",
            f"{lang}:{actual_bid}", note=f"chunk_pages={chunk_pages}",
        )
        stats["enqueued"] += 1 if inserted else 0
    return stats


def archive_file_book_id(lang: str, archive_item: str, filename: str) -> str:
    digest = hashlib.sha1(filename.encode("utf-8")).hexdigest()[:10]
    safe_item = re.sub(r"[^A-Za-z0-9._-]+", "_", archive_item)[:60]
    return f"archivefile:{lang}:{safe_item}:{digest}"


def archive_file_title(base_title: str, filename: str) -> str:
    stem = re.sub(r"\.pdf$", "", filename, flags=re.I).strip()
    base = (base_title or "").strip()
    if not base:
        return stem
    if stem and stem.casefold() not in base.casefold():
        return f"{base} — {stem}"
    return base


def _enqueue_pending_archive_files(
    qcon: sqlite3.Connection,
    cat_con: sqlite3.Connection,
    budget: int,
    *,
    max_mb: float,
    max_queue_depth: Optional[int] = None,
    dry_run: bool = False,
) -> Dict[str, int]:
    stats = {"enqueued": 0, "failed": 0}
    if budget <= 0:
        return stats
    rows = qcon.execute(
        "SELECT * FROM recovery_archive_files WHERE status='pending' ORDER BY id LIMIT ?", (budget,)
    ).fetchall()
    for row in rows:
        if stats["enqueued"] >= budget:
            break
        if max_queue_depth is not None and queue_pending(qcon) >= max_queue_depth:
            break
        pf = dict(row)
        if dry_run:
            stats["enqueued"] += 1
            continue
        original = qcon.execute("SELECT * FROM tasks WHERE id=?", (pf["original_task_id"],)).fetchone()
        if original is None:
            qcon.execute(
                "UPDATE recovery_archive_files SET status='dead', note='original task missing', updated_at=? WHERE id=?",
                (time.time(), pf["id"]),
            )
            qcon.commit()
            stats["failed"] += 1
            continue
        orig = dict(original)
        lang = pf["lang"]
        cat = catalog_row(cat_con, lang, orig["book_id"]) or {}
        synthetic_bid = archive_file_book_id(lang, pf["archive_item"], pf["filename"])
        candidate_payload = {
            "lang": lang,
            "book_id": synthetic_bid,
            "title": archive_file_title(cat.get("title") or orig.get("book_id") or "", pf["filename"]),
            "author": cat.get("author") or "",
            "fann": cat.get("fann") or orig.get("fann") or "other",
            "maslak": cat.get("maslak") or "",
            "century": cat.get("century"),
            "downloads": cat.get("downloads") or 0,
            "year": cat.get("year") or "",
            "source": "archivefile",
            "page": f"https://archive.org/details/{pf['archive_item']}",
            "pdf": "",
            "archive_item": pf["archive_item"],
            "archive_pdf": pf["filename"],
        }
        task_payload = {
            "candidate": candidate_payload,
            "catalog_book_id": orig["book_id"],
            "lang": lang,
            "archive_item": pf["archive_item"],
            "archive_pdf": pf["filename"],
            "max_mb": min(MAX_HARD_MB, max(20.0, float(max_mb))),
            "recovery_of": orig["id"],
            "recovery_group": "archive_multi",
        }
        task_candidate = {
            "lang": lang,
            "book_id": synthetic_bid,
            "source": "archivefile",
            "fann": candidate_payload["fann"],
            "priority": int(orig.get("priority") or 1200),
            "task_type": "archive_file",
            "payload": task_payload,
            "max_attempts": 2,
        }
        inserted = enqueue_tasks(qcon, [task_candidate])
        target_row = qcon.execute(
            "SELECT id, status FROM tasks WHERE lang=? AND book_id=?", (lang, synthetic_bid)
        ).fetchone()
        target_id = int(target_row["id"]) if target_row else None
        now = time.time()
        qcon.execute(
            "UPDATE recovery_archive_files SET status='queued', target_task_id=?, note=?, updated_at=? WHERE id=?",
            (target_id, f"inserted={inserted}", now, pf["id"]),
        )
        qcon.commit()
        record_link(
            qcon, orig["id"], "archive_multi", "archive_file_queued",
            target_row["status"] if target_row else "missing",
            target_task_id=target_id, target_lang=lang, target_book_id=synthetic_bid,
            target_key=f"file:{pf['filename']}", original_result=orig.get("result") or "",
            note=pf["filename"], payload=task_payload,
        )
        stats["enqueued"] += 1
    return stats


def recover_archive(
    qcon: sqlite3.Connection,
    cat_con: sqlite3.Connection,
    lib_con: sqlite3.Connection,
    *,
    metadata_limit: int = 20,
    file_limit: int = 100,
    max_mb: float = MAX_HARD_MB,
    max_queue_depth: Optional[int] = None,
    dry_run: bool = False,
) -> Dict[str, int]:
    effective_mb = min(MAX_HARD_MB, max(20.0, float(max_mb)))
    stats = {
        "metadata_checked": 0, "single_pdf_enqueued": 0, "multi_pdf_items": 0,
        "archive_files_enqueued": 0, "dead": 0, "already_in_library": 0, "missing_catalog": 0,
        "metadata_errors": 0,
    }
    if max_queue_depth is not None and queue_pending(qcon) >= max_queue_depth:
        stats["throttled"] = 1
        return stats
    # First drain any previously planned multi-file candidates.
    flushed = _enqueue_pending_archive_files(
        qcon, cat_con, file_limit, max_mb=effective_mb,
        max_queue_depth=max_queue_depth, dry_run=dry_run,
    )
    stats["archive_files_enqueued"] += flushed["enqueued"]
    remaining_file_budget = max(0, file_limit - flushed["enqueued"])

    rows = qcon.execute(
        "SELECT * FROM tasks t WHERE t.status='skipped' "
        "AND COALESCE(t.task_type,'book')='book' "
        "AND t.book_id NOT LIKE '__recover__:%' "
        "AND t.result LIKE 'skip:archive_no_single_pdf%' "
        "AND NOT EXISTS (SELECT 1 FROM recovery_links rl "
        "                WHERE rl.original_task_id=t.id AND rl.group_name='archive_multi') "
        "ORDER BY t.id LIMIT ?",
        (metadata_limit,),
    ).fetchall()
    for row in rows:
        if max_queue_depth is not None and queue_pending(qcon) >= max_queue_depth and remaining_file_budget <= 0:
            break
        t = dict(row)
        lang, item_id = t["lang"], t["book_id"]
        if library_has(lib_con, lang, item_id):
            record_link(qcon, t["id"], "archive_multi", "already_in_library", "recovered_existing",
                        target_lang=lang, target_book_id=item_id, target_key=f"{lang}:{item_id}",
                        original_result=t.get("result") or "")
            stats["already_in_library"] += 1
            continue
        cat = catalog_row(cat_con, lang, item_id)
        if cat is None:
            record_link(qcon, t["id"], "archive_multi", "missing_catalog", "dead",
                        target_lang=lang, target_book_id=item_id, target_key=f"{lang}:{item_id}",
                        original_result=t.get("result") or "")
            stats["missing_catalog"] += 1
            continue
        if dry_run:
            stats["metadata_checked"] += 1
            continue
        try:
            candidates = archive_pdf_files(item_id, int(effective_mb * 1024 * 1024))
        except Exception as exc:
            stats["metadata_errors"] += 1
            log(f"metadata error for {item_id}: {type(exc).__name__}: {exc}")
            continue
        stats["metadata_checked"] += 1
        if not candidates:
            record_link(qcon, t["id"], "archive_multi", "no_pdf", "dead",
                        target_lang=lang, target_book_id=item_id, target_key=f"plan:{item_id}",
                        original_result=t.get("result") or "",
                        note=f"no accessible PDF <= {effective_mb:g} MB")
            stats["dead"] += 1
            continue
        record_link(
            qcon, t["id"], "archive_multi", "resolved_candidates", "planned",
            target_lang=lang, target_book_id=item_id, target_key=f"plan:{item_id}",
            original_result=t.get("result") or "", note=f"pdfs={len(candidates)}",
        )
        if len(candidates) == 1:
            pdf = candidates[0]
            if max_queue_depth is not None and queue_pending(qcon) >= max_queue_depth:
                break
            payload = {
                "catalog_book_id": item_id, "lang": lang,
                "archive_item": item_id, "archive_pdf": pdf["name"],
                "max_mb": effective_mb, "recovery_of": t["id"],
                "recovery_group": "archive_multi",
            }
            task_candidate = {
                "lang": lang, "book_id": f"__recover__:archive:{item_id}",
                "source": t.get("source") or "archive",
                "fann": t.get("fann") or "other",
                "priority": max(1400, int(t.get("priority") or 0)),
                "task_type": "book", "payload": payload, "max_attempts": 2,
            }
            inserted, _, _ = enqueue_with_provenance(
                qcon, task_candidate, t, "archive_multi", "single_pdf_queued",
                f"file:{pdf['name']}", note=f"size={pdf['size']}",
            )
            stats["single_pdf_enqueued"] += 1 if inserted else 0
        else:
            stats["multi_pdf_items"] += 1
            now = time.time()
            for pdf in candidates:
                qcon.execute(
                    "INSERT OR IGNORE INTO recovery_archive_files "
                    "(original_task_id, archive_item, lang, filename, size, pdf_url, txt_url, "
                    " source, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                    (
                        t["id"], item_id, lang, pdf["name"], int(pdf.get("size") or 0),
                        pdf.get("url") or "", None, pdf.get("source") or "", now, now,
                    ),
                )
            qcon.commit()
            if remaining_file_budget > 0:
                more = _enqueue_pending_archive_files(
                    qcon, cat_con, remaining_file_budget, max_mb=effective_mb,
                    max_queue_depth=max_queue_depth, dry_run=dry_run,
                )
                stats["archive_files_enqueued"] += more["enqueued"]
                remaining_file_budget = max(0, remaining_file_budget - more["enqueued"])
    return stats


def build_report(qcon: sqlite3.Connection) -> Dict[str, Any]:
    init_recovery(qcon)
    task_counts = {r["status"]: r["n"] for r in qcon.execute(
        "SELECT status, COUNT(*) n FROM tasks GROUP BY status"
    )}
    skipped = [dict(r) for r in qcon.execute(
        "SELECT result, COUNT(*) n FROM tasks WHERE status='skipped' GROUP BY result ORDER BY n DESC LIMIT 15"
    )]
    links = [dict(r) for r in qcon.execute(
        "SELECT rl.group_name, rl.action, "
        "CASE "
        " WHEN rl.target_task_id IS NULL THEN rl.status "
        " WHEN t.id IS NULL THEN 'target_missing' "
        " WHEN t.status='done' THEN 'target_done' "
        " WHEN t.status='queued' THEN 'target_queued' "
        " WHEN t.status='leased' THEN 'target_leased' "
        " WHEN t.status='skipped' THEN 'target_skipped' "
        " WHEN t.status='failed' THEN 'target_failed' "
        " ELSE 'target_other' END AS outcome, "
        "COUNT(*) n "
        "FROM recovery_links rl LEFT JOIN tasks t ON t.id=rl.target_task_id "
        "GROUP BY rl.group_name, rl.action, outcome ORDER BY rl.group_name, rl.action, outcome"
    )]
    archive_pending = [dict(r) for r in qcon.execute(
        "SELECT status, COUNT(*) n FROM recovery_archive_files GROUP BY status ORDER BY status"
    )]
    links_total = qcon.execute("SELECT COUNT(*) FROM recovery_links").fetchone()[0]
    return {
        "tasks": task_counts,
        "recovery_links_total": links_total,
        "recovery_outcomes": links,
        "archive_files": archive_pending,
        "top_skipped_reasons": skipped,
    }


WATCH_STOP = False


def _on_watch_signal(signum, _frame) -> None:
    global WATCH_STOP
    WATCH_STOP = True
    log(f"signal {signum}; stopping recovery producer after current cycle")


def ocr_pending_count(qcon: sqlite3.Connection) -> int:
    row = qcon.execute(
        "SELECT COUNT(*) FROM tasks WHERE task_type='ocr' AND status IN ('queued','leased')"
    ).fetchone()
    return int(row[0]) if row else 0


def run_recovery_cycle(
    qcon: sqlite3.Connection,
    cat_con: sqlite3.Connection,
    lib_con: sqlite3.Connection,
    args: argparse.Namespace,
    run_all: bool,
) -> Dict[str, Any]:
    summary: Dict[str, Any] = {
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "queue_pending_before": queue_pending(qcon),
        "ocr_pending_before": ocr_pending_count(qcon),
        "dry_run": args.dry_run,
        "groups": {},
    }
    if run_all or args.exists:
        summary["groups"]["exists"] = recover_exists(qcon, dry_run=args.dry_run)
    if run_all or args.ocr:
        ocr_limit = args.ocr_limit
        current_ocr = ocr_pending_count(qcon)
        if args.ocr_queue_target and args.ocr_queue_target > 0:
            ocr_limit = max(0, min(ocr_limit, int(args.ocr_queue_target) - current_ocr))
        if ocr_limit > 0:
            summary["groups"]["ocr"] = recover_ocr(
                qcon, cat_con, lib_con, limit=ocr_limit,
                chunk_pages=args.ocr_chunk_pages, max_queue_depth=args.max_queue_depth,
                dry_run=args.dry_run,
            )
        else:
            summary["groups"]["ocr"] = {"enqueued": 0, "ocr_queue_target_reached": current_ocr}
    if run_all or args.too_large:
        summary["groups"]["too_large"] = recover_too_large(
            qcon, cat_con, lib_con, limit=args.too_large_limit,
            max_mb=args.too_large_max_mb, max_queue_depth=args.max_queue_depth,
            dry_run=args.dry_run,
        )
    if run_all or args.drive:
        summary["groups"]["drive"] = recover_drive(
            qcon, cat_con, lib_con, limit=args.drive_limit,
            max_mb=args.drive_max_mb, max_queue_depth=args.max_queue_depth,
            dry_run=args.dry_run,
        )
    if run_all or args.archive:
        summary["groups"]["archive_multi"] = recover_archive(
            qcon, cat_con, lib_con, metadata_limit=args.archive_metadata_limit,
            file_limit=args.archive_file_limit, max_mb=args.archive_max_mb,
            max_queue_depth=args.max_queue_depth, dry_run=args.dry_run,
        )
    summary["queue_pending_after"] = queue_pending(qcon)
    summary["ocr_pending_after"] = ocr_pending_count(qcon)
    return summary


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--queue-db", default=DEFAULT_QUEUE_DB)
    parser.add_argument("--catalog-db", default=DEFAULT_CATALOG_DB)
    parser.add_argument("--library-db", default=DEFAULT_LIBRARY_DB)
    parser.add_argument("--all", action="store_true", help="run all recovery groups")
    parser.add_argument("--exists", action="store_true")
    parser.add_argument("--too-large", action="store_true")
    parser.add_argument("--drive", action="store_true")
    parser.add_argument("--ocr", action="store_true")
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--watch", action="store_true", help="run continuously as a recovery producer daemon")
    parser.add_argument("--interval", type=float, default=15.0, help="watch cycle interval seconds")
    parser.add_argument("--ocr-queue-target", type=int, default=0,
                        help="keep at most this many queued/leased OCR tasks (0 = use --ocr-limit)")
    parser.add_argument("--ocr-limit", type=int, default=20)
    parser.add_argument("--ocr-chunk-pages", type=int, default=25)
    parser.add_argument("--too-large-limit", type=int, default=50)
    parser.add_argument("--too-large-max-mb", type=float, default=150.0)
    parser.add_argument("--drive-limit", type=int, default=50)
    parser.add_argument("--drive-max-mb", type=float, default=150.0)
    parser.add_argument("--archive-metadata-limit", type=int, default=20)
    parser.add_argument("--archive-file-limit", type=int, default=100)
    parser.add_argument("--archive-max-mb", type=float, default=MAX_HARD_MB)
    parser.add_argument("--max-queue-depth", type=int, default=400)
    args = parser.parse_args(argv)

    qcon = init_queue(Path(args.queue_db))
    init_recovery(qcon)
    if args.report:
        print(json.dumps(build_report(qcon), ensure_ascii=False, indent=1))
        qcon.close()
        return 0

    run_all = args.all or not any([args.exists, args.too_large, args.drive, args.ocr, args.archive])
    cat_path = Path(args.catalog_db)
    if not cat_path.exists():
        raise SystemExit(f"catalog db not found: {cat_path}")
    cat_con = sqlite3.connect(cat_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    cat_con.row_factory = sqlite3.Row
    cat_con.execute("PRAGMA busy_timeout=30000")
    lib_path = Path(args.library_db)
    if lib_path.exists():
        lib_con = sqlite3.connect(lib_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    else:
        lib_con = sqlite3.connect(":memory:")
        lib_con.execute("CREATE TABLE library (lang TEXT, book_id TEXT)")
    lib_con.execute("PRAGMA busy_timeout=30000")

    if args.watch:
        signal.signal(signal.SIGTERM, _on_watch_signal)
        signal.signal(signal.SIGINT, _on_watch_signal)
        log(
            f"START recovery producer interval={args.interval}s max_queue={args.max_queue_depth} "
            f"ocr_target={args.ocr_queue_target} ocr_limit={args.ocr_limit}"
        )
        cycle = 0
        try:
            while not WATCH_STOP:
                cycle += 1
                t0 = time.time()
                try:
                    summary = run_recovery_cycle(qcon, cat_con, lib_con, args, run_all)
                    summary["cycle"] = cycle
                    summary["seconds"] = round(time.time() - t0, 2)
                except Exception as exc:
                    summary = {
                        "cycle": cycle, "error": f"{type(exc).__name__}: {exc}",
                        "seconds": round(time.time() - t0, 2),
                    }
                print(json.dumps(summary, ensure_ascii=False), flush=True)
                if WATCH_STOP:
                    break
                stop_until = time.time() + max(0.1, float(args.interval))
                while not WATCH_STOP and time.time() < stop_until:
                    time.sleep(min(0.5, max(0.0, stop_until - time.time())))
        finally:
            cat_con.close()
            lib_con.close()
            qcon.close()
            log(f"STOP cycles={cycle}")
        return 0

    try:
        summary = run_recovery_cycle(qcon, cat_con, lib_con, args, run_all)
        print(json.dumps(summary, ensure_ascii=False, indent=1))
    finally:
        cat_con.close()
        lib_con.close()
        qcon.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
