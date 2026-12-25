"""On-demand page-image rendering for archived PDFs.

Books processed by pdftotext/archive_djvu do not have stored page JPEGs. This
module renders a single requested page from the book's archived PDF in S3,
caches the PDF locally, uploads the JPEG back to S3 under pages/page-NNNN.jpg,
and keeps a local mirror so subsequent page views are instant.
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Optional

BUCKET = os.environ.get("MAKTABA_BUCKET", "usmanghani-agentfs")
AGENTFS_ROOT = Path(os.environ.get("MAKTABA_AGENTFS_ROOT", "/data/agentfs"))
PDF_CACHE = Path(os.environ.get("MAKTABA_PDF_CACHE", "/data/maktaba/pdf-cache"))
IMAGE_CACHE = Path(os.environ.get("MAKTABA_PAGE_IMAGE_CACHE", "/data/maktaba/page-image-cache"))
LOCK_DIR = PDF_CACHE / "locks"
MAX_PDF_MB = int(os.environ.get("MAKTABA_RENDER_MAX_PDF_MB", "300"))
MAX_CACHE_MB = int(os.environ.get("MAKTABA_PDF_CACHE_MAX_MB", "2048"))
MAX_IMAGE_CACHE_MB = int(os.environ.get("MAKTABA_IMAGE_CACHE_MAX_MB", "1024"))
RENDER_SLOTS = threading.BoundedSemaphore(int(os.environ.get("MAKTABA_RENDER_CONCURRENCY", "2")))


def _run(cmd: list[str], timeout: int) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stderr or p.stdout or "").strip()
    except Exception as exc:
        return 1, f"{type(exc).__name__}: {exc}"


def _trim_cache(directory: Path, max_mb: int) -> None:
    if not directory.is_dir():
        return
    files = []
    for p in directory.rglob("*"):
        try:
            if p.is_file():
                st = p.stat()
                files.append((st.st_mtime, st.st_size, p))
        except OSError:
            continue
    total = sum(sz for _, sz, _ in files)
    limit = max_mb * 1024 * 1024
    if total <= limit:
        return
    for _, sz, p in sorted(files):
        try:
            p.unlink()
            total -= sz
        except OSError:
            pass
        if total <= limit:
            break


def _local_image_path(image_key: str) -> Path:
    digest = hashlib.sha256(image_key.encode()).hexdigest()[:32]
    suffix = Path(image_key).suffix or ".jpg"
    return IMAGE_CACHE / f"{digest}{suffix}"


def ensure_page_image(
    lang: str,
    book_id: str,
    page: int,
    book: dict[str, Any],
) -> Optional[Path]:
    """Return a local JPEG path for the requested page, rendering on demand."""
    s3_prefix = str(book.get("s3_prefix") or "").rstrip("/")
    original_key = str(book.get("original_key") or "").lstrip("/")
    if not s3_prefix or not original_key:
        return None
    if not original_key.startswith(s3_prefix + "/"):
        # Defensive: archived original must live under this book's S3 prefix.
        prefixed = f"{s3_prefix}/{Path(original_key).name}"
        original_key = prefixed
    image_key = f"{s3_prefix}/pages/page-{int(page):04d}.jpg"
    local_mirror = _local_image_path(image_key)
    if local_mirror.is_file() and local_mirror.stat().st_size > 0:
        return local_mirror
    agentfs_image = AGENTFS_ROOT / image_key
    try:
        if agentfs_image.is_file() and agentfs_image.stat().st_size > 0:
            return agentfs_image
    except OSError:
        pass

    PDF_CACHE.mkdir(parents=True, exist_ok=True)
    IMAGE_CACHE.mkdir(parents=True, exist_ok=True)
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    lock_name = hashlib.sha256(f"{s3_prefix}|{page}".encode()).hexdigest()[:24]
    lock_path = LOCK_DIR / f"{lock_name}.lock"
    with open(lock_path, "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            if local_mirror.is_file() and local_mirror.stat().st_size > 0:
                return local_mirror
            try:
                if agentfs_image.is_file() and agentfs_image.stat().st_size > 0:
                    return agentfs_image
            except OSError:
                pass
            pdf_hash = hashlib.sha256(original_key.encode()).hexdigest()[:32]
            pdf_path = PDF_CACHE / f"{pdf_hash}.pdf"
            if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
                tmp_pdf = PDF_CACHE / f".{pdf_hash}.{os.getpid()}.part"
                code, err = _run(
                    ["aws", "s3", "cp", f"s3://{BUCKET}/{original_key}", str(tmp_pdf), "--only-show-errors"],
                    timeout=180,
                )
                if code != 0 or not tmp_pdf.is_file():
                    try:
                        tmp_pdf.unlink()
                    except OSError:
                        pass
                    print(f"[page-render] download failed {original_key}: {err[:240]}", flush=True)
                    return None
                if tmp_pdf.stat().st_size > MAX_PDF_MB * 1024 * 1024:
                    try:
                        tmp_pdf.unlink()
                    except OSError:
                        pass
                    print(f"[page-render] PDF too large for on-demand render: {original_key}", flush=True)
                    return None
                os.replace(tmp_pdf, pdf_path)
            with RENDER_SLOTS:
                fd, out_prefix = tempfile.mkstemp(prefix="page-", suffix="", dir=str(IMAGE_CACHE))
                os.close(fd)
                try:
                    os.unlink(out_prefix)
                except OSError:
                    pass
                pdftoppm = shutil.which("pdftoppm")
                if not pdftoppm:
                    print("[page-render] pdftoppm not installed", flush=True)
                    return None
                code, err = _run(
                    [
                        pdftoppm, "-f", str(page), "-l", str(page), "-singlefile",
                        "-jpeg", "-jpegopt", "quality=82", "-scale-to", "1600",
                        str(pdf_path), out_prefix,
                    ],
                    timeout=45,
                )
                rendered = Path(out_prefix + ".jpg")
                if code != 0 or not rendered.is_file() or rendered.stat().st_size == 0:
                    print(f"[page-render] pdftoppm failed {original_key} page {page}: {err[:240]}", flush=True)
                    try:
                        rendered.unlink()
                    except OSError:
                        pass
                    return None
                os.replace(rendered, local_mirror)
            # Upload to the shared S3 page-image location (best effort; local
            # mirror already guarantees fast serving for subsequent requests).
            code, err = _run(
                [
                    "aws", "s3", "cp", str(local_mirror), f"s3://{BUCKET}/{image_key}",
                    "--content-type", "image/jpeg", "--only-show-errors",
                ],
                timeout=60,
            )
            if code != 0:
                print(f"[page-render] S3 cache upload failed {image_key}: {err[:200]}", flush=True)
            _trim_cache(IMAGE_CACHE, MAX_IMAGE_CACHE_MB)
            _trim_cache(PDF_CACHE, MAX_CACHE_MB)
            return local_mirror
        finally:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
