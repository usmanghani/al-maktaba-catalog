"""On-demand page images for archived PDFs.

Renders single pages from the book's PDF in S3, keeps a local mirror for
instant repeat views, and stores the JPEG back in S3 under
``<prefix>/pages/page-NNNN.jpg`` in the background.
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
import subprocess
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

AGENTFS_ROOT = Path(os.environ.get("MAKTABA_AGENTFS_ROOT", "/data/agentfs"))
# On the DreamHost/WordPress clone, originals are served from the site's own uploads.
BOOKS_ROOT = Path(os.environ.get("MAKTABA_BOOKS_ROOT", "/home/wp_n7efp3/alahazratnetwork.org"))
PDF_CACHE = Path(os.environ.get("MAKTABA_PDF_CACHE", "/data/maktaba/pdf-cache"))
IMAGE_CACHE = Path(os.environ.get("MAKTABA_PAGE_IMAGE_CACHE", "/data/maktaba/page-image-cache"))
MAX_PDF_MB = int(os.environ.get("MAKTABA_RENDER_MAX_PDF_MB", "300"))
MAX_CACHE_MB = int(os.environ.get("MAKTABA_PDF_CACHE_MAX_MB", "8192"))
MAX_IMAGE_CACHE_MB = int(os.environ.get("MAKTABA_IMAGE_CACHE_MAX_MB", "8192"))
RENDER_SLOTS = threading.BoundedSemaphore(int(os.environ.get("MAKTABA_RENDER_CONCURRENCY", "3")))
THUMB_WIDTH = 320
_background = ThreadPoolExecutor(max_workers=1, thread_name_prefix="page-upload")


def bucket() -> str:
    """S3 bucket with archived books; empty disables remote access."""
    return os.environ.get("MAKTABA_BUCKET", "usmanghani-agentfs")


def _run(cmd: list[str], timeout: int) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
        return p.returncode, (p.stderr or p.stdout or "").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"{type(exc).__name__}: {exc}"


def trim_cache(directory: Path, max_mb: int) -> None:
    files = []
    for entry in os.scandir(directory):
        try:
            if entry.is_file():
                st = entry.stat()
                files.append((st.st_mtime, st.st_size, entry.path))
        except OSError:
            continue
    total = sum(size for _, size, _ in files)
    for _, size, path in sorted(files):
        if total <= max_mb * 1024 * 1024:
            break
        Path(path).unlink(missing_ok=True)
        total -= size


@contextmanager
def _file_lock(name: str) -> Iterator[None]:
    locks = PDF_CACHE / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    with open(locks / f"{name}.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _ready(path: Path) -> bool:
    try:
        return path.stat().st_size > 0
    except OSError:
        return False


def _touch(path: Path) -> Path:
    """Mark a cache entry as recently used so trimming evicts cold files first."""
    try:
        os.utime(path)
    except OSError:
        pass
    return path


def _original_key(book: dict[str, Any]) -> str:
    prefix = str(book.get("s3_prefix") or "").strip("/")
    key = str(book.get("original_key") or "").lstrip("/")
    if not prefix or not key:
        return ""
    # The archived original always lives under this book's own prefix.
    return key if key.startswith(prefix + "/") else f"{prefix}/{Path(key).name}"


# Each download can hold hundreds of megabytes on disk before the cache is trimmed.
_DOWNLOADS = threading.BoundedSemaphore(4)


def _local_path(book: dict[str, Any]) -> Optional[Path]:
    """A PDF already on this machine (WordPress uploads / data directory)."""
    raw = str(book.get("local_path") or "").strip()
    if not raw:
        return None
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = BOOKS_ROOT / raw.lstrip("/")
    try:
        candidate = candidate.resolve()
        root = BOOKS_ROOT.resolve()
    except OSError:
        return None
    if root != candidate and root not in candidate.parents:
        return None
    return candidate if _ready(candidate) else None


def ensure_pdf(book: dict[str, Any]) -> Optional[Path]:
    """Local path of the archived PDF, downloading it once per book."""
    local = _local_path(book)
    if local is not None:
        return _touch(local)
    key = _original_key(book)
    if not key or not bucket():
        return None
    digest = hashlib.sha256(key.encode()).hexdigest()[:32]
    path = PDF_CACHE / f"{digest}.pdf"
    if _ready(path):
        return _touch(path)
    if int(book.get("original_size") or 0) > MAX_PDF_MB * 1024 * 1024:
        return None
    with _file_lock(f"pdf-{digest}"), _DOWNLOADS:
        if _ready(path):
            return path
        tmp = PDF_CACHE / f".{digest}.{uuid.uuid4().hex}.part"
        code, err = 0, ""
        try:
            # The S3 mount avoids the AWS CLI's multi-second start-up.
            shutil.copyfile(AGENTFS_ROOT / key, tmp)
        except OSError:
            code, err = _run(["aws", "s3", "cp", f"s3://{bucket()}/{key}", str(tmp), "--only-show-errors"], timeout=180)
        if code != 0 or not _ready(tmp):
            tmp.unlink(missing_ok=True)
            print(f"[page-render] download failed {key}: {err[:240]}", flush=True)
            return None
        os.replace(tmp, path)
        trim_cache(PDF_CACHE, MAX_CACHE_MB)
        return path


def ensure_page_image(lang: str, book_id: str, page: int, book: dict[str, Any]) -> Optional[Path]:
    """Local JPEG of one page, rendering it on demand."""
    prefix = str(book.get("s3_prefix") or "").strip("/")
    if not prefix:
        return None
    image_key = f"{prefix}/pages/page-{int(page):04d}.jpg"
    digest = hashlib.sha256(image_key.encode()).hexdigest()[:32]
    local = IMAGE_CACHE / f"{digest}.jpg"
    if _ready(local):
        return _touch(local)
    remote = (AGENTFS_ROOT / image_key).resolve()
    if AGENTFS_ROOT.resolve() in remote.parents and _ready(remote):
        return remote
    pdf = ensure_pdf(book)
    if pdf is None:
        return None
    IMAGE_CACHE.mkdir(parents=True, exist_ok=True)
    with _file_lock(f"img-{digest}"):
        if _ready(local):
            return local
        out = IMAGE_CACHE / f".{digest}.{uuid.uuid4().hex}"
        with RENDER_SLOTS:
            code, err = _run(
                ["pdftoppm", "-f", str(page), "-l", str(page), "-singlefile", "-jpeg", "-jpegopt", "quality=84",
                 "-scale-to", "1800", str(pdf), str(out)],
                timeout=60,
            )
        rendered = Path(f"{out}.jpg")
        if code != 0 or not _ready(rendered):
            rendered.unlink(missing_ok=True)
            print(f"[page-render] render failed {image_key}: {err[:240]}", flush=True)
            return None
        os.replace(rendered, local)
    _background.submit(_publish, local, image_key)
    return local


def ensure_thumbnail(lang: str, book_id: str, page: int, book: dict[str, Any]) -> Optional[Path]:
    """Small JPEG used for covers in collections and shared pages."""
    digest = hashlib.sha256(f"{book.get('s3_prefix')}|{page}|{THUMB_WIDTH}".encode()).hexdigest()[:32]
    local = IMAGE_CACHE / f"{digest}.thumb.jpg"
    if _ready(local):
        return _touch(local)
    source = ensure_page_image(lang, book_id, page, book)
    if source is None:
        return None
    from PIL import Image
    IMAGE_CACHE.mkdir(parents=True, exist_ok=True)
    tmp = IMAGE_CACHE / f".{digest}.{uuid.uuid4().hex}.jpg"
    with Image.open(source) as img:
        img.thumbnail((THUMB_WIDTH, THUMB_WIDTH * 2))
        img.convert("RGB").save(tmp, "JPEG", quality=80)
    os.replace(tmp, local)
    return local


def _publish(local: Path, image_key: str) -> None:
    if not bucket():
        return
    code, err = _run(["aws", "s3", "cp", str(local), f"s3://{bucket()}/{image_key}",
                      "--content-type", "image/jpeg", "--only-show-errors"], timeout=60)
    if code != 0:
        print(f"[page-render] S3 upload failed {image_key}: {err[:200]}", flush=True)
    trim_cache(IMAGE_CACHE, MAX_IMAGE_CACHE_MB)
