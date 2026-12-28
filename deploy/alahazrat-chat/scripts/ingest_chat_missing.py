#!/usr/bin/env python3
"""Ingest catalog 'alahazratnetwork' books whose PDF is on the DreamHost disk
but which are not yet in the MySQL library (extracted with pdftotext, page by page).

Run on DreamHost after import_chat_mysql.py:
  set -a; . ~/.config/alahazrat-chat/env; set +a
  PYTHONPATH=/home/wp_n7efp3/chat-libs:/home/wp_n7efp3/alahazrat-chat:/home/wp_n7efp3/alahazrat-chat/app \
    python3 deploy/alahazrat-chat/scripts/ingest_chat_missing.py [--rebuild-search]
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from maktaba.mysql_store import MySQLLibrary, connect, settings_from_env  # noqa: E402
from maktaba.search import build_from_library  # noqa: E402

SITE_ROOT = Path(os.environ.get("MAKTABA_BOOKS_ROOT", "/home/wp_n7efp3/alahazratnetwork.org"))
WP_DB = "alahazratnetwork_org_1"


def pdf_pages(pdf: Path) -> list[str]:
    """Text per PDF page using the PDF's own page boundaries."""
    info = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True, timeout=120)
    count = 0
    for line in info.stdout.splitlines():
        if line.startswith("Pages:"):
            try:
                count = int(line.split(":", 1)[1].strip())
            except ValueError:
                count = 0
    txt = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(pdf), "-"],
                         capture_output=True, text=True, timeout=300).stdout
    pages = txt.split("\f")
    if pages and pages[-1].strip() == "":
        pages = pages[:-1]
    if count and len(pages) != count:
        # Re-run per page range if the form-feed split disagrees with pdfinfo.
        pages = []
        for n in range(1, count + 1):
            p = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", "-f", str(n), "-l", str(n), str(pdf), "-"],
                               capture_output=True, text=True, timeout=60).stdout
            pages.append(p)
    if count and len(pages) < count:
        pages.extend([""] * (count - len(pages)))
    return pages[:count] if count else pages


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rebuild-search", action="store_true")
    ap.add_argument("--limit", type=int, default=100)
    args = ap.parse_args()
    settings = settings_from_env()
    con = connect(settings)
    con.autocommit(True)
    with con.cursor() as cur:
        cur.execute(
            "SELECT b.lang, b.book_id, b.title, b.author, b.fann, b.maslak, b.century, "
            "b.downloads, b.page, b.pdf, b.cover "
            "FROM catalog_books b LEFT JOIN library l ON l.lang=b.lang AND l.book_id=b.book_id "
            "WHERE b.source='alahazratnetwork' AND l.book_id IS NULL ORDER BY b.id LIMIT %s",
            (args.limit,))
        missing = cur.fetchall()
    print(f"missing: {len(missing)}", flush=True)
    lib = MySQLLibrary(settings)
    done = skipped = 0
    for row in missing:
        lang, book_id = row["lang"], row["book_id"]
        wid = book_id.split(":", 1)[1] if ":" in book_id else book_id
        with con.cursor() as cur:
            cur.execute(
                f"SELECT meta_value FROM `{WP_DB}`.raza_postmeta WHERE post_id=%s AND meta_key='__wpdm_files' LIMIT 1",
                (wid,))
            mr = cur.fetchone()
        meta = (mr or {}).get("meta_value") or ""
        urls = re.findall(r's:\d+:"(https?://[^"]+)"', meta)
        local = None
        if urls:
            path = urllib.parse.unquote(urllib.parse.urlparse(urls[0]).path)
            cand = (SITE_ROOT / path.lstrip("/")).resolve()
            if SITE_ROOT.resolve() in cand.parents and cand.is_file() and cand.stat().st_size > 0:
                local = cand
        if local is None:
            # Some WPDM packages store only a relative filename.
            names = re.findall(r's:\d+:"([^"]+\.(?:pdf|PDF))"', meta)
            for name in names:
                cand = (SITE_ROOT / "wp-content/uploads/download-manager-files" / name).resolve()
                if cand.is_file():
                    local = cand
                    break
        if local is None:
            print("skip (no file):", book_id, row["title"][:60], flush=True)
            skipped += 1
            continue
        try:
            pages = pdf_pages(local)
        except Exception as exc:
            print("skip (extract failed):", book_id, exc, flush=True)
            skipped += 1
            continue
        texts = [re.sub(r"[ \t]+", " ", p).strip() for p in pages]
        text_chars = sum(len(t) for t in texts)
        page_count = len(pages)
        sha = hashlib.sha256(local.read_bytes()).hexdigest() if local.stat().st_size < 200 * 1024 * 1024 else ""
        rel = str(local.relative_to(SITE_ROOT.resolve()))
        s3_prefix = f"library/{lang}/chat/alahazratnetwork_{wid}"
        with con.cursor() as cur:
            cur.execute(
                "INSERT INTO library (lang,book_id,title,author,fann,maslak,century,s3_prefix,original_key,"
                "original_size,original_sha256,text_key,text_chars,page_count,content_source,source,source_page,"
                "source_pdf,ingested_at,page_aligned,local_path) VALUES "
                "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "ON DUPLICATE KEY UPDATE title=VALUES(title), local_path=VALUES(local_path), "
                "page_count=VALUES(page_count), text_chars=VALUES(text_chars), ingested_at=VALUES(ingested_at)",
                (lang, book_id, row["title"] or "", row["author"] or "", row["fann"] or "", row["maslak"] or "",
                 row["century"], s3_prefix, rel, local.stat().st_size, sha, rel, text_chars, page_count,
                 "pdftotext", "alahazratnetwork", row["page"] or "", row["pdf"] or "",
                 __import__("time").strftime("%Y-%m-%dT%H:%M:%SZ", __import__("time").gmtime()),
                 1, rel))
            cur.execute("DELETE FROM library_pages WHERE lang=%s AND book_id=%s", (lang, book_id))
            cur.executemany(
                "INSERT INTO library_pages (lang,book_id,page_no,text) VALUES (%s,%s,%s,%s)",
                [(lang, book_id, n, t) for n, t in enumerate(texts, 1) if t])
        done += 1
        print("ingested", book_id, page_count, "pages", text_chars, "chars", local.name[:60], flush=True)
    con.close()
    print(f"done={done} skipped={skipped}", flush=True)
    if args.rebuild_search:
        index_db = os.environ.get("MAKTABA_SEARCH_INDEX", "/home/wp_n7efp3/alahazrat-chat-data/search.sqlite")
        print("rebuilding search:", build_from_library(lib, index_db, progress=True, rebuild=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
