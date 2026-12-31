#!/usr/bin/env python3
"""Build the public OCR viewer data from the WordPress root site + chat library.

Writes ``ocr-data.json`` next to the viewer pages:
  /home/wp_n7efp3/chat.alahazratnetwork.org/ocr/
  /home/wp_n7efp3/ocr.alahazratnetwork.org/
Run on DreamHost; also called after each OCR sync by apply_ocr_sync.py.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path

_here = Path(__file__).resolve()
for _root in (_here.parents[3], _here.parents[1], Path.home() / "alahazrat-chat"):
    if (_root / "maktaba").is_dir():
        sys.path.insert(0, str(_root))
        break
from maktaba.mysql_store import connect, settings_from_env  # noqa: E402

SITE_ROOT = Path(os.environ.get("MAKTABA_BOOKS_ROOT", "/home/wp_n7efp3/alahazratnetwork.org"))
WP_DB = "alahazratnetwork_org_1"
SITE_URL = "https://www.alahazratnetwork.org"
SEARCHABLE_ROOT = SITE_ROOT / "searchable-pdfs"
DEFAULT_OUT = [
    "/home/wp_n7efp3/alahazratnetwork.org/ocr-viewer",
    "/home/wp_n7efp3/chat.alahazratnetwork.org/ocr",
    "/home/wp_n7efp3/ocr.alahazratnetwork.org",
]


def quote_path(rel: str) -> str:
    return SITE_URL + "/" + urllib.parse.quote(rel.lstrip("/"), safe="/")


def safe_book_name(book_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", book_id).strip("-") or "book"


def searchable_pdf_url(book_id: str, lang: str) -> str:
    if not lang:
        return ""
    p = SEARCHABLE_ROOT / lang / (safe_book_name(book_id) + ".pdf")
    if not p.is_file():
        return ""
    return f"{SITE_URL}/searchable-pdfs/{lang}/{safe_book_name(book_id)}.pdf?v={int(p.stat().st_mtime)}"


def local_rel_from_meta(meta: str) -> tuple[str, str]:
    """Return (relative_path, wp_url) from __wpdm_files."""
    urls = re.findall(r's:\d+:"(https?://[^"]+)"', meta or "")
    if urls:
        url = urls[0]
        path = urllib.parse.unquote(urllib.parse.urlparse(url).path)
        return path.lstrip("/"), url
    names = re.findall(r's:\d+:"([^"]+\.(?:pdf|PDF))"', meta or "")
    for name in names:
        rel = "wp-content/uploads/download-manager-files/" + name
        if (SITE_ROOT / rel).is_file():
            return rel, ""
    return "", ""


def build_data() -> dict:
    settings = settings_from_env()
    con = connect(settings)
    with con.cursor() as cur:
        cur.execute(
            f"SELECT p.ID, p.post_title, pm.meta_value AS files "
            f"FROM `{WP_DB}`.raza_posts p "
            f"LEFT JOIN `{WP_DB}`.raza_postmeta pm ON pm.post_id=p.ID AND pm.meta_key='__wpdm_files' "
            f"WHERE p.post_type='wpdmpro' AND p.post_status='publish' ORDER BY p.ID")
        wp_rows = cur.fetchall()
        cur.execute(
            "SELECT lang, book_id, title, author, fann, page_count, text_chars, content_source, "
            "local_path, source FROM library WHERE source='alahazratnetwork'")
        lib = {r["book_id"]: r for r in cur.fetchall()}
        cur.execute(
            "SELECT lang, book_id, title, author, fann FROM catalog_books "
            "WHERE source='alahazratnetwork'")
        cat = {r["book_id"]: r for r in cur.fetchall()}
        cur.execute("SELECT lang, book_id, page_no, CHAR_LENGTH(text) AS chars FROM library_pages")
        pages: dict[str, dict[int, int]] = {}
        for r in cur.fetchall():
            pages.setdefault(r["book_id"], {})[int(r["page_no"])] = int(r["chars"] or 0)
    con.close()

    books = {}
    for w in wp_rows:
        wid = str(w["ID"])
        bid = "alahazratnetwork:" + wid
        lr = lib.get(bid) or {}
        cr = cat.get(bid) or {}
        rel, wp_url = local_rel_from_meta(w.get("files") or "")
        local_path = (lr.get("local_path") or rel or "").strip()
        if local_path and not (SITE_ROOT / local_path).is_file():
            # try to locate by WP meta path
            local_path = rel if rel and (SITE_ROOT / rel).is_file() else ""
        has_pdf = bool(local_path and (SITE_ROOT / local_path).is_file())
        title = lr.get("title") or cr.get("title") or w.get("post_title") or ("Book " + wid)
        title = re.sub(r"\s+Download\s*$", "", str(title)).strip()
        author = lr.get("author") or cr.get("author") or ""
        lang = lr.get("lang") or cr.get("lang") or ""
        fann = lr.get("fann") or cr.get("fann") or ""
        page_count = int(lr.get("page_count") or 0)
        if not page_count and local_path and (SITE_ROOT / local_path).is_file():
            # no library row: still show PDF link; page count unknown
            page_count = 0
        chars_map = pages.get(bid, {}) if lr else {}
        page_chars = [None] * page_count
        for pno, chars in chars_map.items():
            if 1 <= pno <= page_count:
                page_chars[pno - 1] = chars
        present = sum(1 for x in page_chars if x is not None)
        text_pages = sum(1 for x in page_chars if x is not None and x > 0)
        books[bid] = {
            "id": bid,
            "wp_id": int(wid),
            "title": title,
            "author": author,
            "lang": lang,
            "fann": fann,
            "page_count": page_count,
            "present_pages": present,
            "text_pages": text_pages,
            "text_chars": int(lr.get("text_chars") or 0),
            "content_source": lr.get("content_source") or "",
            "page_aligned": int(lr.get("page_aligned") or 0) if lr else 0,
            "in_library": bool(lr),
            "has_pdf": has_pdf,
            "pdf_url": quote_path(local_path) if has_pdf else (wp_url or ""),
            "searchable_pdf_url": searchable_pdf_url(bid, lang),
            "page_chars": page_chars,
        }
    # Include any library alahazratnetwork books that are not WPDM posts in the root site.
    for bid, lr in lib.items():
        if bid in books:
            continue
        wid = int(bid.split(":", 1)[1]) if bid.split(":", 1)[1].isdigit() else 0
        cr = cat.get(bid) or {}
        local_path = (lr.get("local_path") or "").strip()
        has_pdf = bool(local_path and (SITE_ROOT / local_path).is_file())
        page_count = int(lr.get("page_count") or 0)
        chars_map = pages.get(bid, {})
        page_chars = [None] * page_count
        for pno, chars in chars_map.items():
            if 1 <= pno <= page_count:
                page_chars[pno - 1] = chars
        books[bid] = {
            "id": bid, "wp_id": wid, "title": lr.get("title") or cr.get("title") or bid,
            "author": lr.get("author") or cr.get("author") or "",
            "lang": lr.get("lang") or cr.get("lang") or "",
            "fann": lr.get("fann") or cr.get("fann") or "",
            "page_count": page_count,
            "present_pages": sum(1 for x in page_chars if x is not None),
            "text_pages": sum(1 for x in page_chars if x is not None and x > 0),
            "text_chars": int(lr.get("text_chars") or 0),
            "content_source": lr.get("content_source") or "",
            "page_aligned": int(lr.get("page_aligned") or 0),
            "in_library": True, "has_pdf": has_pdf,
            "pdf_url": quote_path(local_path) if has_pdf else "",
            "searchable_pdf_url": searchable_pdf_url(bid, str(lr.get("lang") or cr.get("lang") or "")),
            "page_chars": page_chars,
        }
    rows = list(books.values())
    total_pages = sum(b["page_count"] for b in rows)
    present_pages = sum(b["present_pages"] for b in rows)
    text_pages = sum(b["text_pages"] for b in rows)
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "site_url": SITE_URL,
        "totals": {
            "books": len(rows), "books_in_library": sum(1 for b in rows if b["in_library"]),
            "total_pages": total_pages, "present_pages": present_pages, "text_pages": text_pages,
            "complete_books": sum(1 for b in rows if b["page_count"] and b["present_pages"] >= b["page_count"]),
            "partial_books": sum(1 for b in rows if 0 < b["present_pages"] < b["page_count"]),
            "none_books": sum(1 for b in rows if b["present_pages"] == 0),
        },
        "books": rows,
    }


def write_viewer(out_dirs: list[str]) -> dict:
    data = build_data()
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for d in out_dirs:
        p = Path(d)
        p.mkdir(parents=True, exist_ok=True)
        (p / "ocr-data.json").write_text(payload, encoding="utf-8")
        # Copy static viewer assets from the deployed script's viewer folder if present.
        viewer = Path(__file__).resolve().parents[1] / "viewer"
        if viewer.is_dir():
            for name in ("index.html", "ocr.css", "ocr.js", "Amiri-Regular.ttf"):
                src = viewer / name
                if src.is_file():
                    (p / name).write_bytes(src.read_bytes())
    return data


def main() -> int:
    dirs = DEFAULT_OUT
    if os.environ.get("OCR_VIEWER_OUT"):
        dirs = [x for x in os.environ["OCR_VIEWER_OUT"].split(":") if x]
    data = write_viewer(dirs)
    print(json.dumps({"generated": data["generated_at"], "totals": data["totals"], "out": dirs}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
