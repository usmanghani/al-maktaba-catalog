"""Page metadata, text and image callbacks for Maktaba eval-set management."""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from . import page_render
from .eval_store import EvalStore, era_for_century

DEFAULT_LIBRARY_DB = os.environ.get("MAKTABA_LIBRARY_DB", "/data/maktaba/library.sqlite")


class MaktabaEvalPageSource:
    def __init__(self, library_db: str | Path = DEFAULT_LIBRARY_DB) -> None:
        self.library_db = str(library_db)

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(f"file:{self.library_db}?mode=ro", uri=True, timeout=10)
        con.row_factory = sqlite3.Row
        return con

    def meta_lookup(self, lang: str, book_id: str, page_no: int) -> Dict[str, Any]:
        con = self._connect()
        try:
            b = con.execute(
                "SELECT lang, book_id, title, author, century, page_count, content_source FROM library WHERE lang=? AND book_id=?",
                (lang, book_id),
            ).fetchone()
            r = con.execute(
                "SELECT text FROM library_pages WHERE lang=? AND book_id=? AND page_no=?",
                (lang, book_id, int(page_no)),
            ).fetchone()
        finally:
            con.close()
        text = (r["text"] if r else "") or ""
        content_source = (b["content_source"] if b else "") or ""
        century = b["century"] if b else None
        return {
            "lang": (b["lang"] if b else lang) or lang,
            "title": (b["title"] if b else "") or book_id,
            "author": (b["author"] if b else "") or "",
            "century": century,
            "work_era": era_for_century(century),
            "content_source": content_source,
            "reference_text": text,
            "reference_source": "vlm_ocr_stored" if content_source == "vlm_ocr" else ("pdf_text_stored" if text else "empty"),
            "category": "raster_only" if content_source == "vlm_ocr" else "text_image",
        }

    def image_lookup(self, lang: str, book_id: str, page_no: int, meta: Dict[str, Any]) -> Optional[Path]:
        con = self._connect()
        try:
            row = con.execute("SELECT * FROM library WHERE lang=? AND book_id=?", (lang, book_id)).fetchone()
        finally:
            con.close()
        if not row:
            return None
        book = dict(row)
        img = page_render.ensure_page_image(lang, book_id, int(page_no), book)
        if img and Path(img).is_file():
            return Path(img)
        # Fallback for books without s3_prefix or cached by page_render (e.g. very large PDFs).
        candidates = []
        if book.get("local_path"):
            lp = Path(str(book["local_path"]))
            candidates.append(lp if lp.is_absolute() else Path("/data/agentfs") / lp)
        ok = str(book.get("original_key") or "").lstrip("/")
        if ok:
            candidates.append(Path("/data/agentfs") / ok)
        pref = str(book.get("s3_prefix") or "").strip("/")
        if pref:
            candidates.append(Path("/data/agentfs") / pref / "book.pdf")
        pdf = next((p for p in candidates if p.is_file()), None)
        if pdf is None:
            return None
        cache_dir = Path(os.environ.get("MAKTABA_EVAL_STORE_DIR", "/data/maktaba/ocr-eval")) / "page-cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha1(f"{book_id}:{int(page_no)}".encode("utf-8")).hexdigest()[:24]
        out = cache_dir / f"{key}.jpg"
        if out.is_file() and out.stat().st_size > 1000:
            return out
        with tempfile.TemporaryDirectory(prefix="evp-", dir=str(cache_dir)) as td:
            prefix = str(Path(td) / "p")
            subprocess.run(
                ["pdftoppm", "-f", str(int(page_no)), "-l", str(int(page_no)), "-singlefile", "-r", "120",
                 "-jpeg", "-jpegopt", "quality=85", str(pdf), prefix],
                check=False, timeout=90, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            produced = Path(prefix + ".jpg")
            if produced.is_file() and produced.stat().st_size > 0:
                os.replace(produced, out)
                return out
        return None


def book_coverage(lang: str, book_id: str, library_db: str | Path = DEFAULT_LIBRARY_DB) -> Dict[str, Any]:
    con = sqlite3.connect(f"file:{library_db}?mode=ro", uri=True, timeout=15)
    try:
        row = con.execute("SELECT page_count FROM library WHERE lang=? AND book_id=?", (lang, book_id)).fetchone()
        pc = int(row[0] or 0) if row else 0
        arr = [None] * pc if pc > 0 else []
        for p, chars in con.execute(
            "SELECT page_no, length(text) FROM library_pages WHERE lang=? AND book_id=?", (lang, book_id)
        ):
            p = int(p)
            if 1 <= p <= len(arr):
                arr[p - 1] = int(chars or 0)
    finally:
        con.close()
    present = sum(1 for x in arr if x is not None)
    text_pages = sum(1 for x in arr if x is not None and x > 0)
    return {
        "lang": lang,
        "id": book_id,
        "page_count": pc,
        "present_pages": present,
        "text_pages": text_pages,
        "details_loaded": True,
        "page_chars": arr,
    }


def book_page_text(lang: str, book_id: str, page_no: int, library_db: str | Path = DEFAULT_LIBRARY_DB) -> Optional[Dict[str, Any]]:
    """Return stored page text from library_pages for the OCR viewer panel."""
    pno = int(page_no)
    if not book_id or pno < 1:
        return None
    con = sqlite3.connect(f"file:{library_db}?mode=ro", uri=True, timeout=10)
    try:
        row = con.execute(
            "SELECT page_count, content_source, title, lang FROM library WHERE lang=? AND book_id=?",
            (lang, book_id),
        ).fetchone()
        if row is None and lang:
            row = con.execute(
                "SELECT page_count, content_source, title, lang FROM library WHERE book_id=?",
                (book_id,),
            ).fetchone()
        if row is None:
            return None
        pc, cs, title, real_lang = int(row[0] or 0), row[1] or "", row[2] or book_id, row[3] or lang
        trow = con.execute(
            "SELECT text FROM library_pages WHERE lang=? AND book_id=? AND page_no=?",
            (real_lang, book_id, pno),
        ).fetchone()
        text = (trow[0] or "") if trow else ""
        return {
            "lang": real_lang, "id": book_id, "page": pno, "page_count": pc,
            "title": title, "content_source": cs, "text": text, "chars": len(text),
        }
    finally:
        con.close()


def format_book_text(title: str, book_id: str, page_count: int, pages: Dict[int, str], content_source: str = "") -> str:
    """Format full-book extracted text with explicit page-number headers."""
    pc = max(int(page_count or 0), max(pages.keys(), default=0))
    head = [
        f"Title: {title}",
        f"Book ID: {book_id}",
        f"Source: {content_source or 'library_pages'}",
        f"Pages: {pc}",
        "Extracted text with page numbers alongside the original book pages.",
        "",
    ]
    out = list(head)
    for n in range(1, pc + 1):
        t = (pages.get(n) or "").strip()
        out.append("=" * 64)
        out.append(f"PAGE {n} of {pc}")
        out.append("=" * 64)
        out.append("")
        out.append(t if t else "[No extracted text on this page]")
        out.append("")
    return "\n".join(out)


def book_text_export(lang: str, book_id: str, library_db: str | Path = DEFAULT_LIBRARY_DB) -> Optional[tuple[str, str]]:
    if not book_id:
        return None
    con = sqlite3.connect(f"file:{library_db}?mode=ro", uri=True, timeout=15)
    try:
        row = con.execute(
            "SELECT lang, page_count, content_source, title FROM library WHERE book_id=?",
            (book_id,),
        ).fetchone()
        if row is None:
            return None
        real_lang = row[0] or lang
        pages = {
            int(p): (t or "") for p, t in con.execute(
                "SELECT page_no, text FROM library_pages WHERE lang=? AND book_id=?",
                (real_lang, book_id),
            )
        }
        content = format_book_text(row[3] or book_id, book_id, int(row[1] or 0), pages, row[2] or "")
        fname = re.sub(r"[^A-Za-z0-9_.-]+", "-", book_id).strip("-") or "book"
        return f"{fname}-extracted-text.txt", content
    finally:
        con.close()


def make_store(root: str | Path, library_db: str | Path = DEFAULT_LIBRARY_DB) -> EvalStore:
    src = MaktabaEvalPageSource(library_db)
    return EvalStore(root, meta_lookup=src.meta_lookup, image_lookup=src.image_lookup)
