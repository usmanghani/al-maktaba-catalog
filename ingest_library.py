#!/usr/bin/env python3
"""Ingest downloadable books into S3, extract their text, and index them for the reader.

For each selected catalog record:
  1. download the original file (direct `pdf` URL; optional archive.org metadata resolution)
  2. extract text (archive.org `_djvu.txt` when present, otherwise `pdftotext`)
  3. store in S3 (bucket usmanghani-agentfs) under:
         library/<lang>/<fann>/<book-slug>/book.pdf
         library/<lang>/<fann>/<book-slug>/content.txt
         library/<lang>/<fann>/<book-slug>/metadata.json
  4. index pages + metadata + full text in library.sqlite (FTS5)
  5. refresh S3 manifest: library/index/manifest.jsonl

Resumable: already-ingested (lang, book_id) entries are skipped unless --replace.
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import html as html_lib
import http.cookiejar
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

HOME = Path.home()
DEFAULT_BUCKET = "usmanghani-agentfs"
DEFAULT_PROFILE = "agentfs-s3"
DEFAULT_LIBRARY_DB = "/data/maktaba/library.sqlite"
DEFAULT_CATALOG_DB = "/data/maktaba/catalog.sqlite"
DEFAULT_WORK_DIR = "/data/work/maktaba-ingest"
SKIP_SOURCES = {"archive", "idara", "telegram", "rekhta", "scribd"}
USER_AGENT = "maktaba-library-ingest/0.1 (+https://github.com/usmanghani/al-maktaba-catalog)"

LIBRARY_SCHEMA = """
CREATE TABLE IF NOT EXISTS library (
    lang TEXT NOT NULL,
    book_id TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    fann TEXT NOT NULL DEFAULT '',
    maslak TEXT NOT NULL DEFAULT '',
    century INTEGER,
    s3_prefix TEXT NOT NULL,
    original_key TEXT NOT NULL,
    original_size INTEGER NOT NULL,
    original_sha256 TEXT NOT NULL,
    text_key TEXT NOT NULL,
    text_chars INTEGER NOT NULL,
    page_count INTEGER NOT NULL,
    content_source TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    source_page TEXT NOT NULL DEFAULT '',
    source_pdf TEXT NOT NULL DEFAULT '',
    ingested_at TEXT NOT NULL,
    -- 1 when library_pages.page_no is the PDF's own page number.
    page_aligned INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (lang, book_id)
);
CREATE TABLE IF NOT EXISTS library_pages (
    lang TEXT NOT NULL,
    book_id TEXT NOT NULL,
    page_no INTEGER NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (lang, book_id, page_no)
);
CREATE TABLE IF NOT EXISTS ocr_chunks (
    lang TEXT NOT NULL,
    book_id TEXT NOT NULL,
    page_start INTEGER NOT NULL,
    page_end INTEGER NOT NULL,
    total_pages INTEGER NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (lang, book_id, page_start, page_end)
);
""";


def log(message: str) -> None:
    print(f"[ingest] {message}", flush=True)


def run(cmd: List[str], timeout: int = 300, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"command failed ({proc.returncode}): {' '.join(cmd[:5])}... {proc.stderr.decode('utf-8', 'replace')[:400]}"
        )
    return proc


def aws_upload(profile: str, bucket: str, key: str, local_path: Path, content_type: str) -> str:
    proc = run(
        [
            "aws", "--profile", profile, "s3api", "put-object",
            "--bucket", bucket, "--key", key, "--body", str(local_path),
            "--content-type", content_type, "--output", "json",
        ],
        timeout=600,
    )
    try:
        out = json.loads(proc.stdout.decode("utf-8"))
        return out.get("VersionId", "")
    except Exception:
        return ""


RTL_RUN_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF\u200c\u200d]+")


def normalize_text(text: str, source: str = "") -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "").replace("\ufeff", "")
    text = "".join(ch for ch in text if ch in "\n\t\f" or ord(ch) >= 32)
    # Drop bidi embedding/override controls that pollute extracted text.
    text = re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text)
    # KitaboSunnat PDFs embed RTL fonts in visual order (each word letter-reversed).
    if source == "kitabosunnat":
        text = RTL_RUN_RE.sub(lambda m: m.group(0)[::-1], text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    # Form feeds mark page ends; leading ones are blank pages and must survive.
    return text.strip(" \t\n")


def text_quality_ok(text: str, lang: str) -> Tuple[bool, str]:
    """Reject legacy-font/garbled extractions that are not in the language script."""
    if lang == "hi":
        compact = re.sub(r"\s+", "", text)
        dev = sum(1 for ch in compact if "\u0900" <= ch <= "\u097f")
        ratio = dev / max(1, len(compact))
        if ratio < 0.4:
            return False, f"non_devanagari_text:{ratio:.2f}"
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    if len(lines) >= 20 and len(set(lines)) / len(lines) < 0.12:
        return False, f"repetitive_text:{len(set(lines))}/{len(lines)}"
    pages = text.count("\f") + 1
    if pages >= 8:
        density = len(text) / pages
        if density < 180:
            return False, f"sparse_text:{density:.0f}c/page"
    if lang in ("ur", "ar", "en"):
        from maktaba.text import text_quality
        ok, reason = text_quality(text, lang)
        if not ok:
            if reason == "no_text":
                return False, "no_text"
            return False, reason
    return True, ""


def split_pages(text: str, max_chars: int = 3200) -> List[str]:
    """One entry per printed page when the text marks them, else fixed-size chunks."""
    if "\f" in text:
        # Blank pages stay, so that entry n is always page n of the PDF.
        pages = [p.strip() for p in text.removesuffix("\f").split("\f")]
        return pages if any(pages) else []
    pages = []
    rest = text.strip()
    while rest:
        if len(rest) <= max_chars:
            pages.append(rest)
            break
        cut = rest.rfind("\n", 0, max_chars)
        if cut < max_chars // 2:
            cut = rest.rfind(" ", 0, max_chars)
        if cut < max_chars // 2:
            cut = max_chars
        pages.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    return pages


def pdf_page_count(pdf_path: Path) -> int:
    proc = subprocess.run(["pdfinfo", str(pdf_path)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120)
    found = re.search(rb"^Pages:\s+(\d+)", proc.stdout, re.M)
    return int(found.group(1)) if found else 0


def extract_pdf_text(pdf_path: Path, timeout: int = 240) -> str:
    proc = subprocess.run(
        ["pdftotext", "-enc", "UTF-8", str(pdf_path), "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.decode("utf-8", "replace")


DRIVE_ID_RE = re.compile(r"(?:[?&]id=|/file/d/|/d/)([A-Za-z0-9_-]{10,})")


def drive_file_id(url: str) -> str:
    """Return the Google Drive file id for common Drive URLs, or empty string."""
    if not url:
        return ""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return ""
    if not any(h in host for h in ("drive.google.com", "drive.usercontent.google.com", "docs.google.com")):
        return ""
    m = DRIVE_ID_RE.search(url)
    return m.group(1) if m else ""


def parse_drive_confirm_form(html_text: str, base_url: str) -> Optional[str]:
    """Parse a Drive virus-scan/interstitial HTML form into a download URL."""
    form_match = re.search(r"<form\b[^>]*>(.*?)</form>", html_text, re.I | re.S)
    if not form_match:
        return None
    form_tag = re.search(r"<form\b[^>]*>", html_text, re.I | re.S)
    action_match = re.search(r'action\s*=\s*["\']([^"\']+)["\']', form_tag.group(0) if form_tag else "", re.I)
    if not action_match:
        return None
    action = html_lib.unescape(action_match.group(1))
    params: Dict[str, str] = {}
    for inp in re.findall(r"<input\b[^>]*>", form_match.group(1), re.I | re.S):
        nm = re.search(r'name\s*=\s*["\']([^"\']+)["\']', inp, re.I)
        vm = re.search(r'value\s*=\s*["\']([^"\']*)["\']', inp, re.I)
        if nm:
            params[html_lib.unescape(nm.group(1))] = html_lib.unescape(vm.group(1)) if vm else ""
    url = urllib.parse.urljoin(base_url, action)
    if params:
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
        query.extend(params.items())
        url = urllib.parse.urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), parts.fragment)
        )
    return url


def download_url(url: str, dest: Path, max_bytes: int) -> Tuple[bool, str, int, str]:
    """Download URL to dest; returns (ok, kind, size, sha256).

    Google Drive links are resolved through drive.usercontent.google.com and
    confirmation-form HTML is followed with a cookie jar before retrying.
    """
    drive_id = drive_file_id(url)
    if drive_id:
        quoted = urllib.parse.quote(drive_id)
        urls = [
            f"https://drive.usercontent.google.com/download?id={quoted}&export=download&confirm=t",
            f"https://drive.google.com/uc?export=download&id={quoted}&confirm=t",
        ]
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    else:
        urls = [url]
        opener = urllib.request.build_opener()
    seen = set()
    last_error = ""
    while urls:
        candidate = urls.pop(0)
        if candidate in seen:
            continue
        seen.add(candidate)
        req = urllib.request.Request(candidate, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
        try:
            with opener.open(req, timeout=45) as resp:
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit() and int(cl) > max_bytes:
                    return False, f"too_large:{cl}", 0, ""
                ctype = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype or "application/xhtml" in ctype:
                    if drive_id:
                        raw = resp.read(min(max_bytes, 1024 * 1024))
                        nxt = parse_drive_confirm_form(raw.decode("utf-8", "replace"), resp.geturl())
                        if not nxt:
                            fallback = f"https://drive.usercontent.google.com/download?id={urllib.parse.quote(drive_id)}&export=download&confirm=t"
                            nxt = fallback if fallback not in seen else ""
                        if nxt and nxt not in seen:
                            urls.insert(0, nxt)
                            continue
                    return False, "html_response", 0, ""
                size = 0
                h = hashlib.sha256()
                with open(dest, "wb") as out:
                    while True:
                        chunk = resp.read(1024 * 256)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > max_bytes:
                            return False, "too_large_stream", 0, ""
                        h.update(chunk)
                        out.write(chunk)
        except Exception as exc:
            last_error = f"download_error:{str(exc)[:90]}"
            if urls:
                continue
            return False, last_error, 0, ""
        if size == 0:
            if urls:
                continue
            return False, "empty_file", 0, ""
        with open(dest, "rb") as fh:
            head = fh.read(5)
        if head.startswith(b"%PDF"):
            return True, "pdf", size, h.hexdigest()
        if head.startswith((b"<!DOCTYPE", b"<html", b"<HTML")):
            if drive_id:
                try:
                    with open(dest, "rb") as fh:
                        body = fh.read(min(max_bytes, 1024 * 1024)).decode("utf-8", "replace")
                    nxt = parse_drive_confirm_form(body, candidate)
                except Exception:
                    nxt = None
                if nxt and nxt not in seen:
                    urls.insert(0, nxt)
                    continue
            if urls:
                continue
            return False, "html_file", 0, ""
        return True, "bin", size, h.hexdigest()
    return False, (last_error or "download_error:drive_failed"), 0, ""


def _archive_metadata(book_id: str) -> List[Dict[str, Any]]:
    meta_url = "https://archive.org/metadata/" + urllib.parse.quote(book_id)
    try:
        req = urllib.request.Request(meta_url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=25) as resp:
            meta = json.load(resp)
    except Exception as exc:
        raise RuntimeError(f"archive metadata failed: {exc}") from exc
    files = meta.get("files") or []
    return files if isinstance(files, list) else []


def _archive_pdfs_from_files(book_id: str, files: List[Dict[str, Any]], max_bytes: int) -> List[Dict[str, Any]]:
    valid = []
    for f in files:
        name = str(f.get("name", ""))
        if not name.lower().endswith(".pdf"):
            continue
        if str(f.get("private") or "").lower() == "true":
            continue
        size_raw = str(f.get("size", "0"))
        if not size_raw.isdigit():
            continue
        size = int(size_raw)
        if size <= 0 or size > max_bytes:
            continue
        valid.append({
            "name": name,
            "size": size,
            "source": str(f.get("source") or ""),
            "url": "https://archive.org/download/" + urllib.parse.quote(book_id) + "/" + urllib.parse.quote(name),
        })
    originals = [f for f in valid if f["source"] == "original"]
    return originals if originals else valid


def _archive_txt_for(files: List[Dict[str, Any]], book_id: str, pdf_name: Optional[str]) -> Optional[Dict[str, Any]]:
    txts = [f for f in files if str(f.get("name", "")).lower().endswith("_djvu.txt")]
    if not txts:
        return None
    chosen = None
    if pdf_name:
        stem = re.sub(r"\.pdf$", "", pdf_name, flags=re.I).casefold()
        for t in txts:
            name = str(t.get("name", ""))
            if name.casefold().startswith(stem) or stem in name.casefold():
                chosen = t
                break
    if chosen is None and len(txts) == 1:
        chosen = txts[0]
    if chosen is None:
        return None
    name = str(chosen.get("name", ""))
    return {
        "txt_name": name,
        "txt_url": "https://archive.org/download/" + urllib.parse.quote(book_id) + "/" + urllib.parse.quote(name),
    }


def archive_pdf_files(book_id: str, max_bytes: int) -> List[Dict[str, Any]]:
    """List accessible original (or fallback derived) PDFs for an archive item."""
    files = _archive_metadata(book_id)
    if not files:
        return []
    return _archive_pdfs_from_files(book_id, files, max_bytes)


def resolve_archive_item(book_id: str, max_bytes: int, preferred_pdf: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Resolve an archive.org item to one PDF (preferred filename or sole original PDF) + optional djvu.txt."""
    files = _archive_metadata(book_id)
    if not files:
        return None
    pdfs = _archive_pdfs_from_files(book_id, files, max_bytes)
    chosen = None
    if preferred_pdf:
        target = str(preferred_pdf)
        chosen = next((f for f in pdfs if f["name"] == target), None)
        if chosen is None:
            base = os.path.basename(target)
            chosen = next((f for f in pdfs if os.path.basename(f["name"]) == base), None)
        if chosen is None:
            return None
    elif len(pdfs) == 1:
        chosen = pdfs[0]
    else:
        return None
    txt = _archive_txt_for(files, book_id, chosen["name"])
    return {
        "pdf_name": chosen["name"],
        "pdf_size": chosen["size"],
        "pdf_url": chosen["url"],
        "txt_name": txt.get("txt_name") if txt else None,
        "txt_url": txt.get("txt_url") if txt else None,
    }


def slug_for(lang: str, book_id: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", book_id).strip("._-")[:70] or "book"
    digest = hashlib.sha1(f"{lang}:{book_id}".encode("utf-8")).hexdigest()[:8]
    return f"{base}-{digest}"


def init_library_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path), timeout=30)
    con.execute("PRAGMA busy_timeout=30000")
    try:
        con.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    con.executescript(LIBRARY_SCHEMA)
    if "page_aligned" not in {row[1] for row in con.execute("PRAGMA table_info(library)")}:
        try:
            con.execute("ALTER TABLE library ADD COLUMN page_aligned INTEGER NOT NULL DEFAULT 0")
            # OCR reads page images one by one, so its numbers were always right.
            con.execute("UPDATE library SET page_aligned=1 WHERE content_source='vlm_ocr'")
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc):  # Another worker starting up got there first.
                raise
    con.commit()
    return con


def existing_keys(con: sqlite3.Connection) -> set:
    return {(row[0], row[1]) for row in con.execute("SELECT lang, book_id FROM library")}


def download_pdf_cached(pdf_url: str, pdf_path: Path, max_bytes: int) -> Tuple[bool, str, int, str]:
    """Download a PDF with an on-disk URL cache so retries never re-fetch it."""
    cache_dir = Path(os.environ.get("MAKTABA_DOWNLOAD_CACHE", "/data/maktaba/download-cache"))
    digest = hashlib.sha256(pdf_url.encode("utf-8")).hexdigest()[:32]
    cache_file = cache_dir / f"{digest}.pdf"
    if cache_file.is_file():
        try:
            size = cache_file.stat().st_size
            if 0 < size <= max_bytes:
                shutil.copyfile(cache_file, pdf_path)
                digest_hash = hashlib.sha256()
                with pdf_path.open("rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        digest_hash.update(chunk)
                return True, "pdf", size, digest_hash.hexdigest()
        except OSError:
            pass
    ok, kind, size, sha = download_url(pdf_url, pdf_path, max_bytes)
    if ok and kind == "pdf":
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = cache_file.with_suffix(f".{os.getpid()}.tmp")
            shutil.copyfile(pdf_path, tmp)
            os.replace(tmp, cache_file)
            # Simple cap: keep at most 2 GB of cached PDFs, oldest removed first.
            files = sorted(cache_dir.glob("*.pdf"), key=lambda p: p.stat().st_mtime)
            total = sum(p.stat().st_size for p in files)
            limit = int(os.environ.get("MAKTABA_DOWNLOAD_CACHE_MB", "2048")) * 1024 * 1024
            for old in files:
                if total <= limit:
                    break
                total -= old.stat().st_size
                try:
                    old.unlink()
                except OSError:
                    pass
        except OSError:
            pass
    return ok, kind, size, sha


def ingest_one(
    cand: Dict[str, Any],
    con: sqlite3.Connection,
    bucket: str,
    profile: str,
    max_bytes: int,
    min_text_chars: int,
    work_dir: Path,
    replace: bool,
    preferred_archive_pdf: Optional[str] = None,
    decouple_search: bool = False,
) -> str:
    """Returns status string: 'ingested', 'exists', or 'skip:<reason>'."""
    lang = cand["lang"]
    book_id = cand["book_id"]
    if not replace and (lang, book_id) in existing_keys(con):
        if not decouple_search:
            from maktaba.search import index_book
            index_book(con, lang, book_id)
        return "exists"

    source = cand.get("source") or ""
    site_pages = None
    if source in ("hanafimaktaba", "mawsua"):
        try:
            if source == "hanafimaktaba":
                from maktaba.hanafi_text import fetch_pages
            else:
                from maktaba.mawsua_text import fetch_pages
            key = str(book_id).split(":", 1)[-1]
            fetched = [normalize_text(p, source) for p in fetch_pages(key)]
            if sum(len(p) for p in fetched) >= min_text_chars:
                site_pages = fetched[:12000]
        except Exception:
            site_pages = None

    tmpdir = Path(tempfile.mkdtemp(prefix="book-", dir=str(work_dir)))
    try:
        pdf_path = tmpdir / "book.pdf"
        pdf_url = cand.get("pdf") or ""
        txt_url = None
        txt_name = None
        pdf_size = 0
        sha = ""
        resolved_pdf_url = ""
        text_source = "pdftotext"
        page_aligned = 0
        if site_pages is not None:
            pages = site_pages
            text = "\n\n\f\n\n".join(pages)
            page_count = len(pages)
            text_source = "site_text"
            quality_ok, quality_reason = text_quality_ok(text, lang)
            if not quality_ok:
                return f"skip:{quality_reason}"
        else:
            if pdf_url:
                ok, kind, size, sha = download_pdf_cached(pdf_url, pdf_path, max_bytes)
                if not ok or kind != "pdf":
                    return f"skip:download:{kind}"
                pdf_size = size
            elif cand.get("source") == "archive" or cand.get("archive_item"):
                archive_id = str(cand.get("archive_item") or book_id)
                preferred = cand.get("archive_pdf") or preferred_archive_pdf
                resolved = resolve_archive_item(archive_id, max_bytes, preferred_pdf=preferred)
                if not resolved:
                    return "skip:archive_no_single_pdf"
                pdf_url = resolved["pdf_url"]
                resolved_pdf_url = pdf_url
                txt_url = resolved["txt_url"]
                ok, kind, size, sha = download_pdf_cached(pdf_url, pdf_path, max_bytes)
                if not ok or kind != "pdf":
                    return f"skip:download:{kind}"
                pdf_size = size
            else:
                return "skip:no_pdf_url"

            raw_text = extract_pdf_text(pdf_path)
            pdf_pages = pdf_page_count(pdf_path)
            page_aligned = 0 < pdf_pages == raw_text.count("\f")
            text = normalize_text(raw_text, cand.get("source") or "")
            if txt_url:
                try:
                    req = urllib.request.Request(txt_url, headers={"User-Agent": USER_AGENT})
                    with urllib.request.urlopen(req, timeout=45) as resp:
                        raw = resp.read(min(8 * 1024 * 1024, 4 * 1024 * 1024))
                    djvu = normalize_text(raw.decode("utf-8", "replace"))
                    pdf_ok, _ = text_quality_ok(text, lang)
                    djvu_ok, _ = text_quality_ok(djvu, lang)
                    if len(djvu) > len(text) or (djvu_ok and not pdf_ok):
                        try:
                            paged = paged_archive_text(txt_url, pdf_pages)
                        except (OSError, ValueError, SyntaxError):  # ElementTree's ParseError is a SyntaxError.
                            paged = ""
                        # Unpaged text is still searchable; realign_library.py retries its page numbers.
                        text, page_aligned = paged or djvu, bool(paged)
                        text_source = "archive_djvu"
                except Exception:
                    pass

            if len(text) < min_text_chars:
                return f"skip:no_text:{len(text)}"
            quality_ok, quality_reason = text_quality_ok(text, lang)
            if not quality_ok:
                return f"skip:{quality_reason}"

            pages = split_pages(text)
            if not pages:
                return "skip:no_pages"
            # cap extremely long OCR dumps per book (keep first 2000 pages)
            pages = pages[:2000]
            page_count = len(pages)

        fann = (cand.get("fann") or "").strip() or "other"
        slug = slug_for(lang, book_id)
        prefix = f"library/{lang}/{fann}/{slug}"
        original_key = "" if site_pages is not None else f"{prefix}/book.pdf"
        text_key = f"{prefix}/content.txt"
        meta_key = f"{prefix}/metadata.json"

        content_path = tmpdir / "content.txt"
        content_path.write_text("\n\n\f\n\n".join(pages), encoding="utf-8")
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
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
            "source_page": cand.get("page", "") or cand.get("url", ""),
            "source_pdf": cand.get("pdf", "") or resolved_pdf_url,
            "s3_prefix": prefix,
            "original_key": original_key,
            "original_size": pdf_size,
            "original_sha256": sha,
            "text_key": text_key,
            "text_chars": len(text),
            "page_count": page_count,
            "content_source": text_source,
            "ingested_at": now,
            "attribution": "Al-Maktaba al-Basiqa — https://github.com/abuameerkhusraw/al-maktaba-al-basiqa",
        }
        meta_path = tmpdir / "metadata.json"
        meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=1), encoding="utf-8")

        if site_pages is None:
            aws_upload(profile, bucket, original_key, pdf_path, "application/pdf")
        aws_upload(profile, bucket, text_key, content_path, "text/plain; charset=utf-8")
        aws_upload(profile, bucket, meta_key, meta_path, "application/json")

        # Update local library index (delete old rows first if replacing)
        con.execute("DELETE FROM library WHERE lang = ? AND book_id = ?", (lang, book_id))
        con.execute("DELETE FROM library_pages WHERE lang = ? AND book_id = ?", (lang, book_id))
        con.execute(
            "INSERT INTO library (lang, book_id, title, author, fann, maslak, century, s3_prefix, "
            "original_key, original_size, original_sha256, text_key, text_chars, page_count, "
            "content_source, source, source_page, source_pdf, ingested_at, page_aligned) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                lang, book_id, cand.get("title", ""), cand.get("author", ""), fann,
                cand.get("maslak", ""), cand.get("century"), prefix, original_key, pdf_size, sha,
                text_key, len(text), page_count, text_source, cand.get("source", ""),
                cand.get("page", "") or cand.get("url", ""), cand.get("pdf", "") or resolved_pdf_url, now,
                int(page_aligned),
            ),
        )
        con.executemany(
            "INSERT INTO library_pages (lang, book_id, page_no, text) VALUES (?, ?, ?, ?)",
            [(lang, book_id, i + 1, page) for i, page in enumerate(pages)],
        )
        con.commit()
        if not decouple_search:
            from maktaba.search import index_book
            index_book(con, lang, book_id)
        return f"ingested:{page_count}p,{len(text)}c,{pdf_size}b,{text_source}"
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def paged_archive_text(url: str, pdf_pages: int) -> str:
    """archive.org OCR with a form feed after every page, or '' when it does not match the PDF page for page.

    ``url`` is the item's PDF or ``_djvu.txt``; both sit beside the ``_djvu.xml`` read here.
    """
    from maktaba.documents import archive_page_texts
    pages = archive_page_texts(re.sub(r"(?:(?:_text)?\.pdf|_djvu\.txt)$", "_djvu.xml", url, flags=re.I))
    if not pages or len(pages) != pdf_pages:
        return ""
    return normalize_text("".join(page + "\f" for page in pages))


def candidate_order(cands: List[Dict[str, Any]], per_bucket: int) -> List[Dict[str, Any]]:
    counts: Dict[str, int] = collections.Counter()
    first: List[Dict[str, Any]] = []
    rest: List[Dict[str, Any]] = []
    for cand in cands:
        fann = (cand.get("fann") or "other").strip() or "other"
        if counts[fann] < per_bucket:
            first.append(cand)
            counts[fann] += 1
        else:
            rest.append(cand)
    return first + rest


def upload_manifest(con: sqlite3.Connection, bucket: str, profile: str, work_dir: Path) -> None:
    rows = con.execute(
        "SELECT lang, book_id, title, author, fann, maslak, century, source, s3_prefix, "
        "original_key, original_size, original_sha256, text_key, text_chars, page_count, "
        "content_source, source_page, ingested_at FROM library ORDER BY lang, fann, title"
    ).fetchall()
    cols = ["lang", "book_id", "title", "author", "fann", "maslak", "century", "source", "s3_prefix",
            "original_key", "original_size", "original_sha256", "text_key", "text_chars", "page_count",
            "content_source", "source_page", "ingested_at"]
    p = work_dir / "manifest.jsonl"
    with open(p, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(dict(zip(cols, row)), ensure_ascii=False) + "\n")
    aws_upload(profile, bucket, "library/index/manifest.jsonl", p, "application/x-ndjson")
    cats = con.execute("SELECT lang, fann, COUNT(*) FROM library GROUP BY lang, fann ORDER BY lang, fann").fetchall()
    cp = work_dir / "categories.json"
    cp.write_text(json.dumps(
        {"generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
         "buckets": {f"{l}/{f}": n for l, f, n in cats},
         "total": sum(n for _, _, n in cats)},
        ensure_ascii=False, indent=1), encoding="utf-8")
    aws_upload(profile, bucket, "library/index/categories.json", cp, "application/json")


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--catalog-db", default=DEFAULT_CATALOG_DB)
    parser.add_argument("--library-db", default=DEFAULT_LIBRARY_DB)
    parser.add_argument("--bucket", default=DEFAULT_BUCKET)
    parser.add_argument("--profile", default=DEFAULT_PROFILE)
    parser.add_argument("--work-dir", default=DEFAULT_WORK_DIR)
    parser.add_argument("--limit", type=int, default=12, help="number of new books to ingest")
    parser.add_argument("--langs", default="ur,ar,en,hi")
    parser.add_argument("--per-bucket", type=int, default=1, help="try N books per (lang, fann) before filling")
    parser.add_argument("--max-mb", type=float, default=20.0, help="max original file size in MB")
    parser.add_argument("--min-text-chars", type=int, default=400)
    parser.add_argument("--sources", default="", help="comma-separated direct sources to allow (default: all non-skipped)")
    parser.add_argument("--include-archive", action="store_true", help="also try archive.org source records")
    parser.add_argument("--replace", action="store_true", help="re-ingest existing (lang, book_id)")
    parser.add_argument("--book-ids", default="", help="comma-separated exact book_ids to ingest (ignores selection quotas)")
    parser.add_argument("--max-attempts", type=int, default=200)
    parser.add_argument("--sleep", type=float, default=0.2)
    args = parser.parse_args(list(argv) if argv is not None else None)

    catalog_db = Path(args.catalog_db)
    library_db = Path(args.library_db)
    work_dir = Path(args.work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "tmp").mkdir(exist_ok=True)
    max_bytes = int(args.max_mb * 1024 * 1024)
    sources = [s.strip() for s in args.sources.split(",") if s.strip()] if args.sources else None

    cat = sqlite3.connect(catalog_db.resolve().as_uri() + "?mode=ro", uri=True)
    cat.row_factory = sqlite3.Row
    con = init_library_db(library_db)
    existing = existing_keys(con)

    if args.book_ids:
        ids = [x.strip() for x in args.book_ids.split(",") if x.strip()]
        placeholders = ",".join("?" * len(ids))
        rows = [dict(r) for r in cat.execute(
            "SELECT lang, book_id, title, author, fann, maslak, century, downloads, year, source, "
            f"page, pdf FROM books WHERE book_id IN ({placeholders})", ids)]
        by_id = {r["book_id"]: r for r in rows}
        attempts = 0
        total_new = 0
        for bid in ids:
            cand = by_id.get(bid)
            if not cand:
                log(f"missing catalog record: {bid}")
                continue
            attempts += 1
            status = ingest_one(cand, con, args.bucket, args.profile, max_bytes,
                                args.min_text_chars, work_dir / "tmp", args.replace)
            log(f"{'OK' if status.startswith('ingested') else 'skip'} [{cand['lang']}/{cand.get('fann') or 'other'}] "
                f"{bid[:45]} | {status}")
            if status.startswith("ingested"):
                total_new += 1
        cat.close()
        upload_manifest(con, args.bucket, args.profile, work_dir)
        summary = {
            "target": len(ids), "ingested_this_run": total_new, "attempts": attempts,
            "total_library": con.execute("SELECT COUNT(*) FROM library").fetchone()[0],
            "by_lang_fann": [list(r) for r in con.execute(
                "SELECT lang, fann, COUNT(*) FROM library GROUP BY lang, fann ORDER BY lang, fann")],
        }
        con.close()
        print(json.dumps(summary, ensure_ascii=False, indent=1))
        return 0

    langs = [x.strip() for x in args.langs.split(",") if x.strip()]
    if not langs:
        parser.error("no languages")

    # Build per-language candidate lists ordered by popularity.
    skip = (SKIP_SOURCES - {"archive"}) if args.include_archive else SKIP_SOURCES
    candidates: Dict[str, List[Dict[str, Any]]] = {}
    for lang in langs:
        sql = (
            "SELECT lang, book_id, title, author, fann, maslak, century, downloads, year, source, "
            "page, pdf FROM books WHERE lang = ? AND (pdf != '' OR source = 'archive')"
        )
        params: List[Any] = [lang]
        if sources:
            placeholders = ",".join("?" * len(sources))
            sql += f" AND source IN ({placeholders})"
            params.extend(sources)
        else:
            placeholders = ",".join("?" * len(skip))
            sql += f" AND source NOT IN ({placeholders})"
            params.extend(sorted(skip))
        sql += " ORDER BY downloads DESC, id ASC"
        rows = [dict(r) for r in cat.execute(sql, params)]
        # avoid re-trying already ingested records unless --replace
        rows = [r for r in rows if args.replace or (lang, r["book_id"]) not in existing]
        candidates[lang] = candidate_order(rows, max(1, args.per_bucket))
    cat.close()

    quota = {lang: args.limit // len(langs) for lang in langs}
    for i in range(args.limit % len(langs)):
        quota[langs[i]] += 1
    idx = {lang: 0 for lang in langs}
    got = {lang: 0 for lang in langs}
    total_new = 0
    attempts = 0
    log(f"target={args.limit} langs={quota} max_mb={args.max_mb} db={library_db} bucket={args.bucket}")

    while sum(got.values()) < args.limit and attempts < args.max_attempts:
        progressed = False
        for lang in langs:
            if got[lang] >= quota[lang] or sum(got.values()) >= args.limit:
                continue
            cand_list = candidates.get(lang, [])
            while idx[lang] < len(cand_list):
                cand = cand_list[idx[lang]]
                idx[lang] += 1
                if not args.replace and (lang, cand["book_id"]) in existing:
                    continue
                attempts += 1
                progressed = True
                status = ingest_one(
                    cand, con, args.bucket, args.profile, max_bytes,
                    args.min_text_chars, work_dir / "tmp", args.replace,
                )
                if status.startswith("ingested"):
                    got[lang] += 1
                    total_new += 1
                    existing.add((lang, cand["book_id"]))
                    log(f"OK [{lang}/{cand.get('fann') or 'other'}] {cand['book_id'][:45]} | {cand.get('title','')[:45]} | {status}")
                else:
                    log(f"skip [{lang}] {cand['book_id'][:45]} | {status}")
                if got[lang] >= quota[lang] or sum(got.values()) >= args.limit or attempts >= args.max_attempts:
                    break
                time.sleep(max(0.0, args.sleep))
            if got[lang] >= quota[lang] or sum(got.values()) >= args.limit or attempts >= args.max_attempts:
                continue
        if not progressed:
            break

    upload_manifest(con, args.bucket, args.profile, work_dir)
    summary = {
        "target": args.limit,
        "ingested_this_run": total_new,
        "attempts": attempts,
        "total_library": con.execute("SELECT COUNT(*) FROM library").fetchone()[0],
        "by_lang_fann": [list(r) for r in con.execute("SELECT lang, fann, COUNT(*) FROM library GROUP BY lang, fann ORDER BY lang, fann")],
    }
    con.close()
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
