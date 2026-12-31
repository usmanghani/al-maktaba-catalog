#!/usr/bin/env python3
"""Build a new searchable PDF from a book's scan + stored VLM OCR text.

The original PDF is only read, never modified. The new PDF renders each original
page as a JPEG image and adds an invisible Unicode text layer (PDF text render
mode 3) using the book's page-aligned OCR text. Output goes to the public
searchable-pdfs directory and is linked separately from the original PDF.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PUBLIC_ROOT = Path(os.environ.get("MAKTABA_BOOKS_ROOT", "/home/wp_n7efp3/alahazratnetwork.org"))
SEARCHABLE_ROOT = Path(os.environ.get("MAKTABA_SEARCHABLE_PDF_ROOT", "/home/wp_n7efp3/alahazratnetwork.org/searchable-pdfs"))
FONT_ROOT = Path("/home/wp_n7efp3/alahazrat-chat/app/static/fonts")
FONT_PATH = FONT_ROOT / "Amiri-Regular.ttf"
FONT_DEVANAGARI_PATH = FONT_ROOT / "NotoSansDevanagari.ttf"
DPI = 150

_here = Path(__file__).resolve()
for _root in (_here.parents[3], _here.parents[1], Path.home() / "alahazrat-chat"):
    if (_root / "maktaba").is_dir():
        sys.path.insert(0, str(_root))
        break
from maktaba.mysql_store import connect, settings_from_env  # noqa: E402


def safe_name(book_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", book_id).strip("-") or "book"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_book(book_id: str):
    con = connect(settings_from_env())
    try:
        with con.cursor() as cur:
            cur.execute(
                "SELECT lang, book_id, title, author, page_count, content_source, source, local_path "
                "FROM library WHERE book_id=%s LIMIT 1", (book_id,))
            row = cur.fetchone()
            if not row:
                return None, []
            if isinstance(row, dict):
                info = dict(row)
            else:
                cols = [d[0] for d in cur.description]
                info = dict(zip(cols, row))
            cur.execute(
                "SELECT page_no, text FROM library_pages WHERE lang=%s AND book_id=%s ORDER BY page_no",
                (info["lang"], book_id))
            pages = {}
            for r in cur.fetchall():
                if isinstance(r, dict):
                    pages[int(r["page_no"])] = r.get("text") or ""
                else:
                    pages[int(r[0])] = r[1] or ""
            return info, pages
    finally:
        con.close()


def wrap_text(text: str, font_name: str, font_size: float, max_width: float):
    from reportlab.pdfbase import pdfmetrics
    lines = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        raw = raw.strip()
        if not raw:
            continue
        words = raw.split(" ")
        line = ""
        for word in words:
            candidate = (line + " " + word) if line else word
            if pdfmetrics.stringWidth(candidate, font_name, font_size) <= max_width:
                line = candidate
            else:
                if line:
                    lines.append(line)
                line = word
                # Break an overlong token by characters.
                while pdfmetrics.stringWidth(line, font_name, font_size) > max_width and len(line) > 1:
                    cut = len(line) - 1
                    while cut > 1 and pdfmetrics.stringWidth(line[:cut], font_name, font_size) > max_width:
                        cut -= 1
                    lines.append(line[:cut])
                    line = line[cut:]
        if line:
            lines.append(line)
    return lines


def build(book_id: str, force: bool = False) -> int:
    info, pages = load_book(book_id)
    if not info:
        print(f"book not found: {book_id}", flush=True)
        return 2
    if not force and info.get("content_source") != "vlm_ocr":
        print(f"skip {book_id}: content_source={info.get('content_source')!r} (not VLM OCR)", flush=True)
        return 3
    page_count = int(info.get("page_count") or 0)
    if page_count <= 0:
        print(f"skip {book_id}: no page_count", flush=True)
        return 3
    if not force and len(pages) < page_count:
        print(f"skip {book_id}: OCR pages {len(pages)}/{page_count} incomplete", flush=True)
        return 3
    local_path = (info.get("local_path") or "").strip()
    if not local_path:
        print(f"skip {book_id}: no local_path", flush=True)
        return 3
    original = Path(local_path) if local_path.startswith("/") else PUBLIC_ROOT / local_path
    if not original.is_file():
        print(f"skip {book_id}: original PDF missing: {original}", flush=True)
        return 3
    if not FONT_PATH.is_file():
        print(f"missing font: {FONT_PATH}", flush=True)
        return 2

    from PIL import Image
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    from bidi.algorithm import get_display

    pdfmetrics.registerFont(TTFont("Amiri", str(FONT_PATH)))
    if FONT_DEVANAGARI_PATH.is_file():
        pdfmetrics.registerFont(TTFont("Devanagari", str(FONT_DEVANAGARI_PATH)))
    font_name = "Amiri"
    out_dir = SEARCHABLE_ROOT / str(info.get("lang") or "und")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{safe_name(book_id)}.pdf"
    before_hash = sha256(original)
    tmp_out = out_path.with_suffix(".pdf.tmp")
    print(f"building {book_id}: pages={page_count} original={original} ({original.stat().st_size} bytes)", flush=True)
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="searchable-pdf-") as td:
        td_path = Path(td)
        prefix = td_path / "page"
        cmd = ["pdftoppm", "-jpeg", "-r", str(DPI), "-jpegopt", "quality=85", str(original), str(prefix)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=1200)
        if r.returncode != 0:
            print("pdftoppm failed:", r.stderr.strip()[-500:], flush=True)
            return 4
        images = sorted(td_path.glob("page-*.jpg"), key=lambda p: int(re.search(r"-(\d+)\.jpg$", p.name).group(1)))
        if not images:
            print("no page images rendered", flush=True)
            return 4
        c = canvas.Canvas(str(tmp_out), pageCompression=1)
        c.setTitle(str(info.get("title") or book_id))
        c.setAuthor(str(info.get("author") or "Alahazrat Network"))
        c.setSubject("Searchable scan copy generated by Alahazrat Network; original PDF unchanged")
        c.setCreator("Alahazrat Network searchable PDF builder")
        for idx, img_path in enumerate(images, start=1):
            with Image.open(img_path) as im:
                px_w, px_h = im.size
            pw = px_w * 72.0 / DPI
            ph = px_h * 72.0 / DPI
            c.setPageSize((pw, ph))
            c.drawImage(str(img_path), 0, 0, width=pw, height=ph, preserveAspectRatio=False, mask=None)
            text = (pages.get(idx) or "").strip()
            if text:
                page_font = "Devanagari" if any(0x0900 <= ord(ch) <= 0x097F for ch in text) else font_name
                margin = max(12.0, min(pw, ph) * 0.04)
                max_width = max(40.0, pw - 2 * margin)
                fs = 7.0
                while fs >= 1.0:
                    lines = wrap_text(text, page_font, fs, max_width)
                    leading = fs * 1.18
                    if len(lines) * leading <= (ph - 2 * margin):
                        break
                    fs *= 0.85
                lines = wrap_text(text, page_font, fs, max_width)
                leading = fs * 1.18
                to = c.beginText(margin, ph - margin - fs)
                to.setFont(page_font, fs)
                to.setLeading(leading)
                to.setTextRenderMode(3)  # invisible text, selectable/searchable
                # PDF viewers bidi-reorder RTL text on extraction; store visual order
                # so copied text comes back in logical order in PDFium/Chrome.
                base_dir = "R" if str(info.get("lang") or "").lower() in ("ar", "ur", "fa", "ps", "sd", "ug") else "L"
                for line in lines:
                    to.textLine(get_display(line, base_dir=base_dir))
                c.drawText(to)
            c.showPage()
        c.save()
    after_hash = sha256(original)
    if before_hash != after_hash:
        tmp_out.unlink(missing_ok=True)
        print("ERROR: original PDF changed during build", flush=True)
        return 5
    tmp_out.replace(out_path)
    os.chmod(out_path, 0o644)
    rel = out_path.relative_to(PUBLIC_ROOT).as_posix()
    print(f"built {book_id}: {out_path} ({out_path.stat().st_size} bytes) in {time.time()-t0:.1f}s", flush=True)
    print(f"original_sha256={before_hash} original_unchanged=true public_rel={rel}", flush=True)
    return 0


def complete_books(limit: int = 0):
    con = connect(settings_from_env())
    try:
        with con.cursor() as cur:
            cur.execute(
                "SELECT l.lang, l.book_id, l.page_count, COUNT(p.page_no) n "
                "FROM library l LEFT JOIN library_pages p ON p.lang=l.lang AND p.book_id=l.book_id "
                "WHERE l.content_source='vlm_ocr' AND l.page_count>0 "
                "GROUP BY l.lang,l.book_id,l.page_count HAVING n>=l.page_count "
                "ORDER BY l.page_count ASC, l.book_id"
            )
            rows = cur.fetchall()
        out = []
        for r in rows:
            if isinstance(r, dict):
                lang, bid = r["lang"], r["book_id"]
            else:
                lang, bid = r[0], r[1]
            p = SEARCHABLE_ROOT / str(lang) / (safe_name(bid) + ".pdf")
            if p.is_file():
                continue
            out.append((str(lang), str(bid)))
            if limit and len(out) >= limit:
                break
        return out
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--book-id", action="append", default=[])
    ap.add_argument("--all-complete", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    jobs = list(args.book_id)
    if args.all_complete:
        jobs.extend(bid for _lang, bid in complete_books(args.limit))
    if not jobs:
        print("nothing to do", flush=True)
        return 0
    rc = 0
    for bid in jobs:
        try:
            r = build(bid, force=args.force)
        except Exception as exc:
            print(f"failed {bid}: {type(exc).__name__}: {exc}", flush=True)
            r = 1
        if r not in (0, 3):
            rc = r
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
