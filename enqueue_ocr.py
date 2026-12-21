#!/usr/bin/env python3
"""Enqueue OCR tasks for scanned/unreadable catalog books.

Examples:
  python3 enqueue_ocr.py --book-id <lang>:<book_id> [--book-id ...]
  python3 enqueue_ocr.py --from-skipped --limit 3
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

from maktaba.queue_store import enqueue_tasks, init_queue


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--catalog-db", default="/data/maktaba/catalog.sqlite")
    parser.add_argument("--library-db", default="/data/maktaba/library.sqlite")
    parser.add_argument("--queue-db", default="/data/maktaba/queue.sqlite")
    parser.add_argument("--book-id", action="append", default=[], help="lang:book_id (repeatable)")
    parser.add_argument("--from-skipped", action="store_true", help="select books from skipped book tasks")
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--priority", type=int, default=1500)
    args = parser.parse_args()

    cat = sqlite3.connect(Path(args.catalog_db).resolve().as_uri() + "?mode=ro", uri=True)
    cat.row_factory = sqlite3.Row
    lib = sqlite3.connect(Path(args.library_db).resolve().as_uri() + "?mode=ro", uri=True)
    lib.row_factory = sqlite3.Row
    q = init_queue(Path(args.queue_db))

    wanted: List[tuple] = []
    for spec in args.book_id:
        if ":" not in spec:
            raise SystemExit(f"expected lang:book_id, got {spec!r}")
        lang, bid = spec.split(":", 1)
        wanted.append((lang, bid))
    if args.from_skipped:
        rows = q.execute(
            "SELECT lang, book_id FROM tasks WHERE status='skipped' AND COALESCE(task_type,'book')='book' "
            "AND (result LIKE '%no_text%' OR result LIKE '%sparse_text%' OR result LIKE '%repetitive_text%' "
            "OR result LIKE '%non_devanagari%') ORDER BY id LIMIT ?",
            (args.limit,),
        ).fetchall()
        wanted.extend((r["lang"], r["book_id"]) for r in rows)
    wanted = wanted[: args.limit] if args.from_skipped else wanted

    tasks: List[Dict[str, Any]] = []
    for lang, bid in wanted:
        row = cat.execute(
            "SELECT lang, book_id, source, fann FROM books WHERE lang=? AND book_id=?", (lang, bid)
        ).fetchone()
        if row is None:
            print(f"missing catalog record: {lang}:{bid}")
            continue
        if lib.execute("SELECT 1 FROM library WHERE lang=? AND book_id=?", (lang, bid)).fetchone():
            print(f"already in library: {lang}:{bid}")
            continue
        tasks.append({
            "lang": lang,
            "book_id": f"__ocr__:{bid}",
            "source": row["source"] or "",
            "fann": row["fann"] or "other",
            "priority": args.priority,
            "task_type": "ocr",
            "payload": {"catalog_book_id": bid, "lang": lang},
            "max_attempts": 2,
        })
    inserted = enqueue_tasks(q, tasks)
    print(json.dumps({"requested": len(wanted), "enqueued": inserted,
                      "tasks": [{"lang": t["lang"], "source": t["source"], "payload": t["payload"]} for t in tasks]},
                     ensure_ascii=False, indent=1))
    q.close()
    cat.close()
    lib.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
