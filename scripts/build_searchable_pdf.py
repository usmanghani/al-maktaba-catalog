#!/usr/bin/env python3
"""Build searchable PDF copies for the main Maktaba library.

The original archived PDF is only read (and its SHA-256 verified unchanged).
Each page is rendered as a JPEG; an invisible Unicode text layer (PDF text
render mode 3) is added from the stored VLM OCR page text. Outputs are uploaded
to S3 under ``searchable-pdfs/<lang>/<safe-book-id>.pdf`` and recorded in
``/data/maktaba/searchable.sqlite``.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from maktaba import page_render, searchable  # noqa: E402
from maktaba.library import Library  # noqa: E402

LIBRARY_DB = os.environ.get("MAKTABA_LIBRARY_DB", "/data/maktaba/library.sqlite")
FONT_PATH = Path(__file__).resolve().parents[1] / "app" / "static" / "fonts" / "Amiri-Regular.ttf"
FONT_DEVANAGARI_PATH = Path(__file__).resolve().parents[1] / "app" / "static" / "fonts" / "NotoSansDevanagari.ttf"
LOCAL_OUT = Path(os.environ.get("MAKTABA_SEARCHABLE_LOCAL_OUT", "/data/maktaba/searchable-pdfs"))
DISK_BUDGET_MB = int(os.environ.get("MAKTABA_SEARCHABLE_DISK_BUDGET_MB", "4096"))
KEEP_LOCAL = (os.environ.get("MAKTABA_SEARCHABLE_KEEP_LOCAL", "0").strip().lower() in ("1", "true", "yes"))
DPI = 150


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_pages(lang: str, book_id: str) -> dict[int, str]:
    con = sqlite3.connect(f"file:{LIBRARY_DB}?mode=ro", uri=True, timeout=30)
    try:
        rows = con.execute(
            "SELECT page_no, text FROM library_pages WHERE lang=? AND book_id=? ORDER BY page_no",
            (lang, book_id),
        ).fetchall()
        return {int(p): (t or "") for p, t in rows}
    finally:
        con.close()


def wrap_text(text: str, font_name: str, font_size: float, max_width: float):
    from reportlab.pdfbase import pdfmetrics
    lines = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        raw = raw.strip()
        if not raw:
            continue
        line = ""
        for word in raw.split(" "):
            candidate = (line + " " + word) if line else word
            if pdfmetrics.stringWidth(candidate, font_name, font_size) <= max_width:
                line = candidate
            else:
                if line:
                    lines.append(line)
                line = word
                while pdfmetrics.stringWidth(line, font_name, font_size) > max_width and len(line) > 1:
                    cut = len(line) - 1
                    while cut > 1 and pdfmetrics.stringWidth(line[:cut], font_name, font_size) > max_width:
                        cut -= 1
                    lines.append(line[:cut])
                    line = line[cut:]
        if line:
            lines.append(line)
    return lines


def local_disk_mb() -> int:
    total = 0
    if LOCAL_OUT.is_dir():
        for root, _, files in os.walk(LOCAL_OUT):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
    return total // (1024 * 1024)


def upload_to_s3(local_pdf: Path, key: str) -> str:
    # Prefer the mounted S3 filesystem so we don't spawn aws-cli for each book.
    mount = page_render.AGENTFS_ROOT
    if mount.is_dir():
        dest = mount / key
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + f".{os.getpid()}.tmp")
            shutil.copyfile(local_pdf, tmp)
            os.replace(tmp, dest)
            if dest.is_file() and dest.stat().st_size > 0:
                return key
        except OSError:
            pass
    bucket = page_render.bucket()
    if not bucket:
        raise RuntimeError("no S3 bucket configured")
    r = subprocess.run(
        ["aws", "s3", "cp", str(local_pdf), f"s3://{bucket}/{key}", "--only-show-errors"],
        capture_output=True, text=True, timeout=600,
    )
    if r.returncode != 0:
        raise RuntimeError(f"aws s3 cp failed: {(r.stderr or r.stdout).strip()[:300]}")
    return key


def build_book(lib: Library, lang: str, book_id: str, force: bool = False) -> int:
    if not force and searchable.is_available(lang, book_id):
        print(f"skip {lang}/{book_id}: already indexed", flush=True)
        return 0
    if KEEP_LOCAL and local_disk_mb() > DISK_BUDGET_MB:
        print(f"wait: local searchable cache budget exceeded ({DISK_BUDGET_MB} MB)", flush=True)
        return 6
    book = lib.get_book(lang, book_id)
    if not book:
        print(f"skip {lang}/{book_id}: not in library", flush=True)
        return 3
    if not force and (book.get("content_source") or "") != "vlm_ocr":
        print(f"skip {lang}/{book_id}: content_source={book.get('content_source')!r} (not VLM OCR)", flush=True)
        return 3
    page_count = int(book.get("page_count") or 0)
    if page_count <= 0:
        print(f"skip {lang}/{book_id}: no page_count", flush=True)
        return 3
    pages = load_pages(lang, book_id)
    if not force and len(pages) < page_count:
        print(f"skip {lang}/{book_id}: OCR pages {len(pages)}/{page_count} incomplete", flush=True)
        return 3
    if not FONT_PATH.is_file():
        print(f"missing font: {FONT_PATH}", flush=True)
        return 2
    original = page_render.ensure_pdf(book)
    if original is None or not original.is_file():
        print(f"skip {lang}/{book_id}: original PDF unavailable", flush=True)
        return 3
    before_hash = sha256(original)

    from PIL import Image
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    from bidi.algorithm import get_display

    try:
        pdfmetrics.registerFont(TTFont("Amiri", str(FONT_PATH)))
        if FONT_DEVANAGARI_PATH.is_file():
            pdfmetrics.registerFont(TTFont("Devanagari", str(FONT_DEVANAGARI_PATH)))
    except Exception:
        pass
    font_name = "Amiri"
    key = searchable.s3_key(lang, book_id)
    out_dir = LOCAL_OUT / lang
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / (searchable.safe_book_name(book_id) + ".pdf")
    tmp_out = out_path.with_suffix(".pdf.tmp")
    print(f"building {lang}/{book_id}: pages={page_count} original={original} ({original.stat().st_size} bytes)", flush=True)
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="searchable-pdf-") as td:
        td_path = Path(td)
        prefix = td_path / "page"
        r = subprocess.run(
            ["pdftoppm", "-jpeg", "-r", str(DPI), "-jpegopt", "quality=85", str(original), str(prefix)],
            capture_output=True, text=True, timeout=1800,
        )
        if r.returncode != 0:
            print("pdftoppm failed:", r.stderr.strip()[-400:], flush=True)
            return 4
        images = sorted(td_path.glob("page-*.jpg"), key=lambda p: int(re.search(r"-(\d+)\.jpg$", p.name).group(1)))
        if not images:
            print("no page images rendered", flush=True)
            return 4
        c = canvas.Canvas(str(tmp_out), pageCompression=1)
        c.setTitle(str(book.get("title") or book_id))
        c.setAuthor(str(book.get("author") or "Al-Maktaba"))
        c.setSubject("Searchable scan copy generated by Al-Maktaba; original PDF unchanged")
        c.setCreator("Al-Maktaba searchable PDF builder")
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
                to.setTextRenderMode(3)
                # Store visual-order text so PDF viewers bidi-reorder it back to
                # logical order when a user copies or extracts it.
                base_dir = "R" if str(book.get("lang") or lang or "").lower() in ("ar", "ur", "fa", "ps", "sd", "ug") else "L"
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
    upload_to_s3(out_path, key)
    size = out_path.stat().st_size
    sha = sha256(out_path)
    searchable.register(lang, book_id, key, size, sha)
    print(f"built {lang}/{book_id}: {out_path} ({size} bytes) in {time.time()-t0:.1f}s key={key}", flush=True)
    print(f"original_sha256={before_hash} original_unchanged=true", flush=True)
    if not KEEP_LOCAL:
        try:
            out_path.unlink(missing_ok=True)
        except OSError:
            pass
    return 0


def list_complete_vlm(lib: Library, lang: str = "") -> list[tuple[str, str, int]]:
    con = sqlite3.connect(f"file:{LIBRARY_DB}?mode=ro", uri=True, timeout=30)
    try:
        sql = (
            "SELECT l.lang, l.book_id, l.page_count, COUNT(p.page_no) n "
            "FROM library l LEFT JOIN library_pages p ON p.lang=l.lang AND p.book_id=l.book_id "
            "WHERE l.content_source='vlm_ocr' AND l.page_count>0"
        )
        params = []
        if lang:
            sql += " AND l.lang=?"
            params.append(lang)
        sql += " GROUP BY l.lang, l.book_id, l.page_count HAVING n>=l.page_count ORDER BY l.page_count ASC, l.book_id"
        rows = con.execute(sql, params).fetchall()
        return [(str(r[0]), str(r[1]), int(r[2])) for r in rows]
    finally:
        con.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="")
    ap.add_argument("--book-id", action="append", default=[])
    ap.add_argument("--all-vlm-complete", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--skip-existing", action="store_true", default=True)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    lib = Library(LIBRARY_DB)
    jobs: list[tuple[str, str]] = []
    if args.book_id:
        for bid in args.book_id:
            jobs.append((args.lang or "", bid))
    if args.all_vlm_complete:
        done = 0
        for lang, bid, _pages in list_complete_vlm(lib, args.lang):
            if args.limit and done >= args.limit:
                break
            if not args.force and searchable.is_available(lang, bid):
                continue
            jobs.append((lang, bid))
            done += 1
    rc = 0
    for i, (lang, bid) in enumerate(jobs):
        if not lang:
            row = None
            con = sqlite3.connect(f"file:{LIBRARY_DB}?mode=ro", uri=True, timeout=30)
            try:
                row = con.execute("SELECT lang FROM library WHERE book_id=? LIMIT 1", (bid,)).fetchone()
            finally:
                con.close()
            if not row:
                print(f"skip {bid}: lang unknown", flush=True)
                continue
            lang = str(row[0])
        try:
            r = build_book(lib, lang, bid, force=args.force)
        except Exception as exc:
            print(f"failed {lang}/{bid}: {type(exc).__name__}: {exc}", flush=True)
            r = 1
        if r == 6:
            print("stopping batch due to local disk budget", flush=True)
            break
        if r not in (0, 3):
            rc = r
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
