#!/usr/bin/env python3
"""Dedicated OCR/page-image worker for the Al-Maktaba queue.

Claims ``task_type='ocr'`` tasks, downloads/rasterizes the source PDF to page JPEGs,
transcribes each page with the standalone VLM page parser (OpenRouter / compatible
endpoint), stores page images + text + metadata in S3, updates library.sqlite, and
indexes pages for library-wide search.

It waits (without claiming) until the OCR provider is configured (e.g. the OpenRouter
key file appears), so tasks are not burned while credentials are missing.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from ingest_library import (
    DEFAULT_BUCKET,
    DEFAULT_CATALOG_DB,
    DEFAULT_LIBRARY_DB,
    DEFAULT_PROFILE,
    DEFAULT_WORK_DIR,
    aws_upload,
    download_pdf_cached,
    init_library_db,
    normalize_text,
    resolve_archive_item,
    slug_for,
)
from maktaba.page_parser import check_ocr_config, parse_pdf, pdf_page_count
from maktaba.queue_store import (
    claim_task,
    complete_task,
    connect_queue,
    enqueue_index_task,
    enqueue_tasks,
    init_queue,
    register_worker,
    requeue_task,
    worker_clear_task,
    worker_heartbeat,
    worker_set_task,
    worker_stop,
)

STOP = threading.Event()
WORKER_ID = "ocr-worker"


def log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    print(f"{ts} [{WORKER_ID}] {msg}", flush=True)


def write_state(state_dir: Path, state: Dict[str, Any]) -> None:
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        path = state_dir / f"{WORKER_ID}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


class Heartbeat(threading.Thread):
    def __init__(self, queue_db: Path, worker_id: str, lease_seconds: int, interval: float):
        super().__init__(daemon=True)
        self.queue_db = queue_db
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        self.interval = interval
        self.halt = threading.Event()

    def run(self) -> None:
        while not self.halt.wait(self.interval):
            con = None
            try:
                con = connect_queue(self.queue_db)
                worker_heartbeat(con, self.worker_id, self.lease_seconds)
            except Exception as exc:
                if con is not None:
                    try:
                        con.rollback()
                    except Exception:
                        pass
                log(f"HEARTBEAT error: {type(exc).__name__}: {exc}")
            finally:
                if con is not None:
                    try:
                        con.close()
                    except Exception:
                        pass


def fetch_catalog_row(cat_con: sqlite3.Connection, lang: str, book_id: str) -> Optional[Dict[str, Any]]:
    row = cat_con.execute(
        "SELECT lang, book_id, title, author, fann, maslak, century, downloads, year, source, page, pdf "
        "FROM books WHERE lang = ? AND book_id = ?",
        (lang, book_id),
    ).fetchone()
    return dict(row) if row else None


def sync_pages_to_s3(profile: str, bucket: str, local_dir: Path, prefix: str) -> None:
    cmd = [
        "aws", "--profile", profile, "s3", "sync", str(local_dir),
        f"s3://{bucket}/{prefix}/pages/", "--only-show-errors", "--no-progress",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise RuntimeError(f"aws s3 sync failed: {proc.stderr[:400]}")


def _process_incremental_chunk(
    task: Dict[str, Any],
    payload: Dict[str, Any],
    lib_con: sqlite3.Connection,
    qcon: Optional[sqlite3.Connection],
    cand: Dict[str, Any],
    catalog_book_id: str,
    lang: str,
    book_id: str,
    fann: str,
    pdf_path: Path,
    pdf_size: int,
    sha: str,
    resolved_pdf_url: str,
    total_pages: int,
    page_start: int,
    page_end: int,
    args: argparse.Namespace,
    tmpdir: Path,
) -> str:
    """Process a chunk in small contiguous missing sub-ranges, saving each immediately.

    Already non-empty pages in ``library_pages`` are never re-OCR'd. Successful pages
    are persisted even if sibling pages fail, so a task retry only pays for pages
    that are still missing.
    """
    done_pages = {
        int(r[0]) for r in lib_con.execute(
            "SELECT page_no FROM library_pages WHERE lang=? AND book_id=? AND page_no BETWEEN ? AND ? AND length(trim(text))>0",
            (lang, book_id, page_start, page_end),
        ).fetchall()
    }
    todo = [p for p in range(page_start, page_end + 1) if p not in done_pages]
    runs: List[tuple] = []
    for p in todo:
        if runs and p == runs[-1][1] + 1:
            runs[-1] = (runs[-1][0], p)
        else:
            runs.append((p, p))
    subranges: List[tuple] = []
    for s, e in runs:
        x = s
        while x <= e:
            subranges.append((x, min(e, x + 3)))
            x += 4

    slug = slug_for(lang, book_id)
    prefix = f"library/{lang}/{fann}/{slug}"
    original_key = f"{prefix}/book.pdf"
    text_key = f"{prefix}/content.txt"
    meta_key = f"{prefix}/metadata.json"
    now0 = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ocr_model = args.model or ""
    saved_pages = 0
    saved_chars = 0
    failed_pages: List[int] = []
    all_pages_out = tmpdir / "pages_out_all"
    all_pages_out.mkdir(parents=True, exist_ok=True)

    for s, e in subranges:
        try:
            res_list = parse_pdf(
                pdf_path, tmpdir / f"pages_{s}", max_pages=e - s + 1, dpi=args.page_dpi,
                max_dim=args.page_max_dim, workers=args.page_concurrency,
                model=args.model or None, backend=args.backend or None, base_url=args.base_url or None,
                max_tokens=args.max_tokens, first_page=s, last_page=e,
                reasoning_effort=getattr(args, "reasoning_effort", None) or None,
                strips=getattr(args, "strips", 1) or 1, strip_scale=getattr(args, "strip_scale", 2.0) or 2.0,
                allow_partial=True,
            )
            sub_nos = list(range(s, s + len(res_list)))
            ok_pairs = []
            batch_failed = []
            for pno, r in zip(sub_nos, res_list):
                if r.get("error"):
                    batch_failed.append(pno)
                    continue
                t = normalize_text(r.get("text") or "")
                if t.strip().upper() in ("[BLANK]", "[UNREADABLE]"):
                    t = ""
                ok_pairs.append((pno, t, r))
                if r.get("model"):
                    ocr_model = r["model"]
            failed_pages.extend(batch_failed)
            if batch_failed:
                err_samples = [f"{pno}:{str(r.get('error') or '')[:140]}" for pno, r in zip(sub_nos, res_list) if r.get("error")][:2]
                log(f"PAGE_ERRORS range={s}-{e} failed={batch_failed} samples={err_samples}")
            if not ok_pairs:
                lib_con.rollback()
                continue

            for pno, _t, r in ok_pairs:
                ip = Path(r.get("image") or "")
                if ip.is_file():
                    ip.replace(all_pages_out / f"page-{pno:04d}.jpg")

            lib_con.executemany(
                "INSERT OR REPLACE INTO library_pages (lang, book_id, page_no, text) VALUES (?, ?, ?, ?)",
                [(lang, book_id, pno, t) for pno, t, _ in ok_pairs],
            )
            rows = lib_con.execute(
                "SELECT page_no, text FROM library_pages WHERE lang=? AND book_id=? ORDER BY page_no",
                (lang, book_id),
            ).fetchall()
            merged = {int(rw[0]): str(rw[1] or "") for rw in rows}
            ordered_texts = [merged[p] for p in sorted(merged)]
            text = "\n\n\f\n\n".join(ordered_texts)
            text_chars_total = sum(len(t) for t in ordered_texts)

            content_path = tmpdir / f"content_{s}.txt"
            content_path.write_text(text, encoding="utf-8")
            now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            metadata = {
                "lang": lang, "book_id": book_id, "title": cand.get("title", ""),
                "author": cand.get("author", ""), "fann": fann, "maslak": cand.get("maslak", ""),
                "century": cand.get("century"), "downloads": cand.get("downloads", 0),
                "year": cand.get("year", ""), "source": cand.get("source", ""),
                "source_page": cand.get("page", "") or "", "source_pdf": cand.get("pdf", "") or resolved_pdf_url,
                "s3_prefix": prefix, "original_key": original_key, "original_size": pdf_size,
                "original_sha256": sha, "text_key": text_key, "text_chars": text_chars_total,
                "page_count": total_pages, "content_source": "vlm_ocr",
                "ocr_backend": ok_pairs[0][2].get("backend") or args.backend or "",
                "ocr_model": ocr_model, "page_images_prefix": f"{prefix}/pages/",
                "ingested_at": now, "page_aligned": 1,
                "attribution": "Al-Maktaba al-Basiqa — https://github.com/abuameerkhusraw/al-maktaba-al-basiqa",
            }
            meta_path = tmpdir / "metadata.json"
            meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=1), encoding="utf-8")

            lib_con.execute("DELETE FROM library WHERE lang = ? AND book_id = ?", (lang, book_id))
            lib_con.execute(
                "INSERT INTO library (lang, book_id, title, author, fann, maslak, century, s3_prefix, "
                "original_key, original_size, original_sha256, text_key, text_chars, page_count, "
                "content_source, source, source_page, source_pdf, ingested_at, page_aligned) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                (
                    lang, book_id, cand.get("title", ""), cand.get("author", ""), fann,
                    cand.get("maslak", ""), cand.get("century"), prefix, original_key, pdf_size, sha,
                    text_key, text_chars_total, total_pages, "vlm_ocr", cand.get("source", ""),
                    cand.get("page", "") or "", cand.get("pdf", "") or resolved_pdf_url, now,
                ),
            )
            lib_con.execute(
                "INSERT OR REPLACE INTO ocr_chunks "
                "(lang, book_id, page_start, page_end, total_pages, model, ingested_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (lang, book_id, min(p for p, _, _ in ok_pairs), max(p for p, _, _ in ok_pairs), total_pages, ocr_model, now),
            )
            lib_con.commit()
            saved_pages += len(ok_pairs)
            saved_chars += sum(len(t) for _p, t, _ in ok_pairs)
        except Exception as exc:
            lib_con.rollback()
            log(f"INCREMENTAL_SUBBATCH_FAIL pages={s}-{e}: {type(exc).__name__}: {str(exc)[:200]}")
            failed_pages.extend(p for p in range(s, e + 1) if p not in failed_pages)

    # Upload to S3 once per task rather than per sub-batch (AWS CLI startup dominates
    # small uploads); SQLite rows are already committed incrementally above.
    if saved_pages > 0:
        try:
            content_path = tmpdir / "content_final.txt"
            content_path.write_text(
                "\n\n\f\n\n".join(
                    str(r[0] or "") for r in lib_con.execute(
                        "SELECT text FROM library_pages WHERE lang=? AND book_id=? ORDER BY page_no", (lang, book_id)
                    ).fetchall()
                ),
                encoding="utf-8",
            )
            aws_upload(args.profile, args.bucket, text_key, content_path, "text/plain; charset=utf-8")
            aws_upload(args.profile, args.bucket, meta_key, tmpdir / "metadata.json", "application/json")
            if any(all_pages_out.iterdir()):
                sync_pages_to_s3(args.profile, args.bucket, all_pages_out, prefix)
        except Exception as exc:
            log(f"S3_BATCH_UPLOAD_WARN book={book_id}: {type(exc).__name__}: {str(exc)[:160]}")

    if saved_pages > 0 and qcon is not None:
        try:
            enqueue_index_task(qcon, lang, book_id, reason="ocr_incremental")
        except Exception as exc:
            log(f"INDEX_ENQUEUE error: {type(exc).__name__}: {exc}")

    if payload.get("chain", False) and qcon is not None and page_end < total_pages:
        next_payload = dict(payload)
        next_payload["page_start"] = page_end + 1
        enqueue_tasks(qcon, [{
            "lang": lang, "book_id": f"__ocr__:{catalog_book_id}__p{page_end + 1}",
            "source": task.get("source") or cand.get("source") or "", "fann": fann,
            "priority": int(task.get("priority") or 0), "task_type": "ocr",
            "payload": next_payload, "max_attempts": 3,
        }])

    if failed_pages:
        raise RuntimeError(
            f"partial_saved:{saved_pages}p_new,{saved_chars}c; "
            f"failed_pages={len(set(failed_pages))} in {page_start}-{page_end}"
        )
    return (
        f"ingested:ocr_chunk:{page_start}-{page_end}/{total_pages}:"
        f"{saved_pages}p_new,{saved_chars}c,{pdf_size}b,{ocr_model}"
    )


def process_ocr_task(
    task: Dict[str, Any],
    cat_con: sqlite3.Connection,
    lib_con: sqlite3.Connection,
    args: argparse.Namespace,
    work_root: Path,
    qcon: Optional[sqlite3.Connection] = None,
) -> str:
    payload: Dict[str, Any] = {}
    try:
        loaded = json.loads(task.get("payload") or "{}")
        if isinstance(loaded, dict):
            payload = loaded
    except Exception:
        payload = {}
    catalog_book_id = payload.get("catalog_book_id") or task["book_id"]
    if catalog_book_id.startswith("__ocr__:"):
        catalog_book_id = catalog_book_id.split(":", 1)[1]
    lang = payload.get("lang") or task["lang"]
    cand = None
    if isinstance(payload.get("candidate"), dict):
        cand = dict(payload["candidate"])
        cand.setdefault("lang", lang)
        if not cand.get("book_id"):
            cand["book_id"] = catalog_book_id
        catalog_book_id = cand["book_id"]
    else:
        cand = fetch_catalog_row(cat_con, lang, catalog_book_id)
    if cand is None:
        return "skip:catalog_missing"

    book_id = cand["book_id"]
    fann = (cand.get("fann") or "").strip() or "other"
    tmpdir = Path(tempfile.mkdtemp(prefix="ocr-", dir=str(work_root)))
    try:
        pdf_path = tmpdir / "book.pdf"
        task_max_mb = float(args.max_mb or 0.0)
        try:
            payload_max_mb = float(payload.get("max_mb") or 0.0)
        except (TypeError, ValueError):
            payload_max_mb = 0.0
        if payload_max_mb > 0:
            task_max_mb = min(200.0, max(task_max_mb, payload_max_mb))
        max_bytes = int(task_max_mb * 1024 * 1024)
        pdf_url = payload.get("pdf") or cand.get("pdf") or ""
        resolved_pdf_url = ""
        txt_url = None
        if pdf_url:
            ok, kind, pdf_size, sha = download_pdf_cached(pdf_url, pdf_path, max_bytes)
            if not ok or kind != "pdf":
                return f"skip:download:{kind}"
        elif cand.get("source") == "archive" or cand.get("archive_item"):
            archive_id = str(cand.get("archive_item") or book_id)
            preferred = payload.get("archive_pdf") or cand.get("archive_pdf")
            resolved = resolve_archive_item(archive_id, max_bytes, preferred_pdf=preferred)
            if not resolved:
                return "skip:archive_no_single_pdf"
            pdf_url = resolved["pdf_url"]
            resolved_pdf_url = pdf_url
            txt_url = resolved.get("txt_url")
            ok, kind, pdf_size, sha = download_pdf_cached(pdf_url, pdf_path, max_bytes)
            if not ok or kind != "pdf":
                return f"skip:download:{kind}"
        else:
            return "skip:no_pdf_url"

        try:
            page_chunk = int(payload.get("page_chunk") or 0)
        except (TypeError, ValueError):
            page_chunk = 0
        try:
            page_start = max(1, int(payload.get("page_start") or 1))
        except (TypeError, ValueError):
            page_start = 1
        pages_dir = tmpdir / "pages"
        if page_chunk > 0:
            total_pages = pdf_page_count(pdf_path)
            if page_start > total_pages:
                return "skip:no_pages_rendered"
            page_end = min(total_pages, page_start + page_chunk - 1)
            if payload.get("incremental"):
                return _process_incremental_chunk(
                    task, payload, lib_con, qcon, cand, catalog_book_id, lang, book_id, fann,
                    pdf_path, pdf_size, sha, resolved_pdf_url, total_pages, page_start, page_end,
                    args, tmpdir,
                )
            results = parse_pdf(
                pdf_path, pages_dir, max_pages=page_chunk, dpi=args.page_dpi,
                max_dim=args.page_max_dim, workers=args.page_concurrency,
                model=args.model or None, backend=args.backend or None, base_url=args.base_url or None,
                max_tokens=args.max_tokens, first_page=page_start, last_page=page_end,
                reasoning_effort=getattr(args, "reasoning_effort", None) or None,
                strips=getattr(args, "strips", 1) or 1, strip_scale=getattr(args, "strip_scale", 2.0) or 2.0,
            )
            actual_page_nos = list(range(page_start, page_start + len(results)))
        else:
            results = parse_pdf(
                pdf_path, pages_dir, max_pages=args.max_pages, dpi=args.page_dpi,
                max_dim=args.page_max_dim, workers=args.page_concurrency,
                model=args.model or None, backend=args.backend or None, base_url=args.base_url or None,
                max_tokens=args.max_tokens, reasoning_effort=getattr(args, "reasoning_effort", None) or None,
                strips=getattr(args, "strips", 1) or 1, strip_scale=getattr(args, "strip_scale", 2.0) or 2.0,
            )
            actual_page_nos = list(range(1, len(results) + 1))
            page_start = 1
            page_end = len(results)
            total_pages = len(results)
        if not results:
            return "skip:no_pages_rendered"

        pages_out = tmpdir / "pages_out"
        pages_out.mkdir(parents=True, exist_ok=True)
        pages_text: List[str] = []
        for res, actual_no in zip(results, actual_page_nos):
            page_text = normalize_text(res.get("text") or "")
            if page_text.strip().upper() in ("[BLANK]", "[UNREADABLE]"):
                page_text = ""
            pages_text.append(page_text)
            image_path = Path(res.get("image") or "")
            if image_path.is_file():
                image_path.replace(pages_out / f"page-{actual_no:04d}.jpg")
        combined_chars = sum(len(t) for t in pages_text)
        if combined_chars < args.min_text_chars:
            return f"skip:ocr_no_text:{combined_chars}"

        existing_rows = lib_con.execute(
            "SELECT page_no, text FROM library_pages WHERE lang=? AND book_id=? "
            "AND NOT (page_no BETWEEN ? AND ?)",
            (lang, book_id, page_start, page_end),
        ).fetchall()
        merged_pages: Dict[int, str] = {int(r[0]): str(r[1]) for r in existing_rows}
        merged_pages.update(dict(zip(actual_page_nos, pages_text)))
        ordered_pages = [merged_pages[p] for p in sorted(merged_pages)]
        text = "\n\n\f\n\n".join(ordered_pages)
        text_chars_total = sum(len(t) for t in ordered_pages)

        slug = slug_for(lang, book_id)
        prefix = f"library/{lang}/{fann}/{slug}"
        original_key = f"{prefix}/book.pdf"
        text_key = f"{prefix}/content.txt"
        meta_key = f"{prefix}/metadata.json"

        content_path = tmpdir / "content.txt"
        content_path.write_text(text, encoding="utf-8")
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ocr_model = results[0].get("model") or args.model or ""
        metadata = {
            "lang": lang,
            "book_id": book_id,
            "title": cand.get("title", ""),
            "author": cand.get("author", ""),
            "fann": fann,
            "maslak": cand.get("maslak", ""),
            "century": cand.get("century"),
            "downloads": cand.get("downloads", 0),
            "year": cand.get("year", ""),
            "source": cand.get("source", ""),
            "source_page": cand.get("page", "") or "",
            "source_pdf": cand.get("pdf", "") or resolved_pdf_url,
            "s3_prefix": prefix,
            "original_key": original_key,
            "original_size": pdf_size,
            "original_sha256": sha,
            "text_key": text_key,
            "text_chars": text_chars_total,
            "page_count": total_pages,
            "content_source": "vlm_ocr",
            "ocr_backend": results[0].get("backend") or args.backend or "",
            "ocr_model": ocr_model,
            "page_images_prefix": f"{prefix}/pages/",
            "ingested_at": now,
            "attribution": "Al-Maktaba al-Basiqa — https://github.com/abuameerkhusraw/al-maktaba-al-basiqa",
        }
        meta_path = tmpdir / "metadata.json"
        meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=1), encoding="utf-8")

        if page_start == 1:
            aws_upload(args.profile, args.bucket, original_key, pdf_path, "application/pdf")
        aws_upload(args.profile, args.bucket, text_key, content_path, "text/plain; charset=utf-8")
        aws_upload(args.profile, args.bucket, meta_key, meta_path, "application/json")
        if any(pages_out.iterdir()):
            sync_pages_to_s3(args.profile, args.bucket, pages_out, prefix)

        lib_con.execute("DELETE FROM library WHERE lang = ? AND book_id = ?", (lang, book_id))
        lib_con.execute(
            "INSERT INTO library (lang, book_id, title, author, fann, maslak, century, s3_prefix, "
            "original_key, original_size, original_sha256, text_key, text_chars, page_count, "
            "content_source, source, source_page, source_pdf, ingested_at, page_aligned) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
            (
                lang, book_id, cand.get("title", ""), cand.get("author", ""), fann,
                cand.get("maslak", ""), cand.get("century"), prefix, original_key, pdf_size, sha,
                text_key, text_chars_total, total_pages, "vlm_ocr", cand.get("source", ""),
                cand.get("page", "") or "", cand.get("pdf", "") or resolved_pdf_url, now,
            ),
        )
        lib_con.execute(
            "DELETE FROM library_pages WHERE lang = ? AND book_id = ? AND page_no BETWEEN ? AND ?",
            (lang, book_id, page_start, page_end),
        )
        lib_con.executemany(
            "INSERT OR REPLACE INTO library_pages (lang, book_id, page_no, text) VALUES (?, ?, ?, ?)",
            [(lang, book_id, pno, txt) for pno, txt in zip(actual_page_nos, pages_text)],
        )
        lib_con.execute(
            "INSERT OR REPLACE INTO ocr_chunks "
            "(lang, book_id, page_start, page_end, total_pages, model, ingested_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (lang, book_id, page_start, page_end, total_pages, ocr_model, now),
        )
        lib_con.commit()
        try:
            if qcon is not None:
                enqueue_index_task(qcon, lang, book_id, reason="ocr")
            else:
                from maktaba.search import index_book
                index_book(lib_con, lang, book_id)
        except Exception as exc:
            log(f"INDEX_ENQUEUE error: {type(exc).__name__}: {exc}")

        if page_chunk > 0 and qcon is not None and page_end < total_pages:
            next_start = page_end + 1
            next_payload: Dict[str, Any] = {
                "catalog_book_id": catalog_book_id,
                "lang": lang,
                "page_start": next_start,
                "page_chunk": page_chunk,
            }
            if isinstance(payload.get("candidate"), dict):
                next_payload["candidate"] = payload["candidate"]
            if payload.get("max_mb"):
                next_payload["max_mb"] = payload["max_mb"]
            enqueue_tasks(qcon, [{
                "lang": lang,
                "book_id": f"__ocr__:{catalog_book_id}__p{next_start}",
                "source": task.get("source") or cand.get("source") or "",
                "fann": fann,
                "priority": int(task.get("priority") or 0),
                "task_type": "ocr",
                "payload": next_payload,
                "max_attempts": 2,
            }])
        if page_chunk > 0:
            return (
                f"ingested:ocr_chunk:{page_start}-{page_end}/{total_pages}:"
                f"{len(pages_text)}p,{combined_chars}c,{pdf_size}b,{ocr_model}"
            )
        return f"ingested:ocr:{len(pages_text)}p,{combined_chars}c,{pdf_size}b,{ocr_model}"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def main(argv: Optional[List[str]] = None) -> int:
    global WORKER_ID
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--worker-id", default=os.environ.get("MAKTABA_OCR_WORKER_ID", ""))
    parser.add_argument("--queue-db", default="/data/maktaba/queue.sqlite")
    parser.add_argument("--catalog-db", default=DEFAULT_CATALOG_DB)
    parser.add_argument("--library-db", default=DEFAULT_LIBRARY_DB)
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--profile", default=DEFAULT_PROFILE)
    parser.add_argument("--work-dir", default=DEFAULT_WORK_DIR)
    parser.add_argument("--state-dir", default="/data/maktaba/ocr-workers")
    parser.add_argument("--max-mb", type=float, default=80.0)
    parser.add_argument("--min-text-chars", type=int, default=20)
    parser.add_argument("--lease-seconds", type=int, default=900)
    parser.add_argument("--heartbeat-seconds", type=float, default=30.0)
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    parser.add_argument("--max-pages", type=int, default=0)
    parser.add_argument("--page-dpi", type=int, default=150)
    parser.add_argument("--page-max-dim", type=int, default=1400)
    parser.add_argument("--page-concurrency", type=int, default=2)
    parser.add_argument("--max-per-source", type=int, default=2)
    parser.add_argument("--min-priority", type=int, default=int(os.environ.get("MAKTABA_OCR_MIN_PRIORITY", "0") or 0))
    parser.add_argument("--max-tokens", type=int, default=16384)
    parser.add_argument("--reasoning-effort", default=os.environ.get("MAKTABA_OCR_REASONING_EFFORT", "none"))
    parser.add_argument("--strips", type=int, default=int(os.environ.get("MAKTABA_OCR_STRIPS", "1")))
    parser.add_argument("--strip-scale", type=float, default=2.0)
    parser.add_argument("--model", default=os.environ.get("MAKTABA_OCR_MODEL", ""))
    parser.add_argument("--backend", default=os.environ.get("MAKTABA_OCR_BACKEND", ""))
    parser.add_argument("--base-url", default=os.environ.get("MAKTABA_OCR_BASE_URL", ""))
    args = parser.parse_args(argv)

    WORKER_ID = args.worker_id or f"ocr-{socket.gethostname().split('.')[0]}-{os.getpid()}"
    queue_db = Path(args.queue_db)
    state_dir = Path(args.state_dir)
    work_root = Path(args.work_dir) / "workers" / WORKER_ID
    work_root.mkdir(parents=True, exist_ok=True)

    qcon = init_queue(queue_db)
    cat_con = sqlite3.connect(Path(args.catalog_db).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    cat_con.row_factory = sqlite3.Row
    cat_con.execute("PRAGMA busy_timeout=30000")
    lib_con = None
    for _ in range(10):
        try:
            lib_con = init_library_db(Path(args.library_db))
            break
        except sqlite3.OperationalError as exc:
            log(f"library init busy: {exc}")
            time.sleep(2)
    if lib_con is None:
        raise SystemExit("could not initialize library database")
    lib_con.execute("PRAGMA busy_timeout=30000")

    def on_signal(signum, _frame):
        log(f"SIGNAL {signum}; finishing current task then exiting")
        STOP.set()

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    register_worker(qcon, WORKER_ID, os.getpid(), socket.gethostname())
    hb = Heartbeat(queue_db, WORKER_ID, args.lease_seconds, args.heartbeat_seconds)
    hb.start()
    counts = {"done": 0, "skipped": 0, "failed": 0}
    base_state = {
        "worker_id": WORKER_ID, "pid": os.getpid(), "queue_db": str(queue_db),
        "started_at": time.time(),
    }
    log(f"START pid={os.getpid()} page_concurrency={args.page_concurrency} max_pages={args.max_pages}")
    last_idle_log = 0.0
    last_cfg_log = 0.0
    credit_cache = {"checked_at": 0.0, "remaining": None}
    try:
        while not STOP.is_set():
            cfg = check_ocr_config()
            if not cfg.get("ok"):
                now = time.time()
                if now - last_cfg_log >= 60.0:
                    log(f"WAITING_CONFIG {cfg.get('error')} backend={cfg.get('backend')} model={cfg.get('model')}")
                    last_cfg_log = now
                write_state(state_dir, {
                    **base_state, "status": "waiting_config", "heartbeat_at": now,
                    "counts": counts, "current_task_id": None, "current_book": None,
                    "config": cfg,
                })
                STOP.wait(10.0)
                continue
            min_credits = float(os.environ.get("MAKTABA_OCR_MIN_CREDITS", "0.5") or 0.0)
            if min_credits > 0 and cfg.get("backend") == "openrouter":
                now = time.time()
                if now - credit_cache["checked_at"] > 60.0:
                    credit_cache["checked_at"] = now
                    try:
                        import urllib.request as _u
                        from maktaba.page_parser import _read_key as _rk
                        _req = _u.Request("https://openrouter.ai/api/v1/credits", headers={
                            "Authorization": f"Bearer {_rk() or ''}", "User-Agent": "Mozilla/5.0",
                        })
                        with _u.urlopen(_req, timeout=10) as _resp:
                            _d = json.loads(_resp.read().decode("utf-8")).get("data") or {}
                        credit_cache["remaining"] = float(_d.get("total_credits") or 0) - float(_d.get("total_usage") or 0)
                    except Exception:
                        credit_cache["remaining"] = None
                rem_cr = credit_cache.get("remaining")
                if rem_cr is not None and rem_cr < min_credits:
                    now = time.time()
                    if now - last_cfg_log >= 60.0:
                        log(f"WAITING_CREDITS remaining=${rem_cr:.2f} < floor=${min_credits:.2f} (preserving reserve for chat)")
                        last_cfg_log = now
                    write_state(state_dir, {
                        **base_state, "status": "waiting_credits", "heartbeat_at": now,
                        "counts": counts, "current_task_id": None, "current_book": None,
                        "credits_remaining": round(rem_cr, 4),
                    })
                    STOP.wait(60.0)
                    continue
            try:
                task = claim_task(
                    qcon, WORKER_ID, args.lease_seconds, max_per_source=args.max_per_source,
                    allowed_types=["ocr"], same_type_source_limit=True,
                    min_priority=args.min_priority or None,
                )
            except sqlite3.OperationalError as exc:
                try:
                    qcon.rollback()
                except Exception:
                    pass
                log(f"CLAIM busy/error: {exc}")
                STOP.wait(2.0)
                continue
            if task is None:
                now = time.time()
                if now - last_idle_log >= 60.0:
                    write_state(state_dir, {
                        **base_state, "status": "idle", "heartbeat_at": now,
                        "counts": counts, "current_task_id": None, "current_book": None,
                    })
                    log(f"IDLE counts={counts}")
                    last_idle_log = now
                STOP.wait(args.poll_seconds)
                continue
            task_id = task["id"]
            try:
                payload = json.loads(task.get("payload") or "{}")
            except Exception:
                payload = {}
            catalog_id = payload.get("catalog_book_id") or task["book_id"]
            book_label = f"{task['lang']}/{catalog_id}"
            worker_set_task(qcon, WORKER_ID, task_id, book_label)
            write_state(state_dir, {
                **base_state, "status": "working", "heartbeat_at": time.time(),
                "counts": counts, "current_task_id": task_id, "current_book": book_label,
                "attempt": task["attempts"],
            })
            t0 = time.time()
            log(f"START task={task_id} attempt={task['attempts']}/{task['max_attempts']} "
                f"source={task['source']} lang={task['lang']} id={catalog_id[:80]}")
            inc_done = inc_skipped = inc_failed = 0
            retry_error: Optional[str] = None
            try:
                res = process_ocr_task(task, cat_con, lib_con, args, work_root, qcon=qcon)
                if res.startswith("ingested"):
                    complete_task(qcon, task_id, WORKER_ID, "done", res)
                    inc_done = 1
                    log(f"DONE task={task_id} duration={time.time()-t0:.2f}s result={res}")
                elif res.startswith("skip:download:"):
                    retry_error = res
                else:
                    complete_task(qcon, task_id, WORKER_ID, "skipped", res)
                    inc_skipped = 1
                    log(f"SKIP task={task_id} duration={time.time()-t0:.2f}s result={res}")
            except Exception as exc:
                retry_error = f"{type(exc).__name__}: {exc}"
                for _con in (lib_con, qcon):
                    try:
                        _con.rollback()
                    except Exception:
                        pass
            if retry_error:
                try:
                    delay = min(300.0, 30.0 * (2 ** max(0, task["attempts"] - 1)))
                    new_status = requeue_task(qcon, task_id, WORKER_ID, retry_error, delay)
                    if new_status == "failed":
                        inc_failed = 1
                        log(f"FAIL task={task_id} duration={time.time()-t0:.2f}s error={retry_error[:300]}")
                    else:
                        log(f"RETRY task={task_id} in={delay:.0f}s error={retry_error[:300]}")
                except Exception as exc:
                    log(f"REQUEUE error task={task_id}: {type(exc).__name__}: {exc}")
            counts["done"] += inc_done
            counts["skipped"] += inc_skipped
            counts["failed"] += inc_failed
            try:
                worker_clear_task(qcon, WORKER_ID, inc_done, inc_failed, inc_skipped)
            except sqlite3.OperationalError as exc:
                log(f"WORKER update error: {exc}")
            write_state(state_dir, {
                **base_state, "status": "idle", "heartbeat_at": time.time(),
                "counts": counts, "current_task_id": None, "current_book": None,
            })
    finally:
        hb.halt.set()
        hb.join(timeout=2.0)
        try:
            worker_stop(qcon, WORKER_ID)
            write_state(state_dir, {
                **base_state, "status": "stopped", "heartbeat_at": time.time(),
                "counts": counts, "current_task_id": None, "current_book": None,
            })
        except Exception as exc:
            log(f"STOP state error: {exc}")
        log(f"STOP counts={counts}")
        lib_con.close()
        cat_con.close()
        qcon.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
