"""Typed page text for Mawsua al-Hanafiyya books (mawsua.com).

The site serves each book's text through
``/api/books/<id>/pages?chunk=N`` — 40 pages per chunk, numbered from 0 until the
last (short or empty) chunk. This module returns one normalized-ready string per
page in sequence order.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

SITE = "https://www.mawsua.com"
USER_AGENT = "Mozilla/5.0 (compatible; AlMaktabaCatalog/1.0)"
CHUNK_PAGES = 40
_BATCH = 4
_MAX_CHUNKS = 500  # ~20,000 pages


def _chunk(book_id: str, index: int) -> Optional[List[str]]:
    url = f"{SITE}/api/books/{book_id}/pages?chunk={index}"
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=35) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            pages = data.get("pages") if isinstance(data, dict) else None
            if not isinstance(pages, list):
                return []
            pages = sorted(pages, key=lambda p: int(p.get("seq") or 0))
            return [str(p.get("text") or "") for p in pages if isinstance(p, dict)]
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 404):
                return []  # past the last chunk
            if attempt == 2:
                return []
            time.sleep(1.5 * (attempt + 1))
        except Exception:
            if attempt == 2:
                return []
            time.sleep(1.5 * (attempt + 1))
    return []


def fetch_pages(book_id: str) -> List[str]:
    pages: List[str] = []
    chunk = 0
    with ThreadPoolExecutor(max_workers=_BATCH) as pool:
        while chunk < _MAX_CHUNKS:
            batch = list(range(chunk, chunk + _BATCH))
            results = list(pool.map(lambda c: _chunk(book_id, c), batch))
            stop = False
            for result in results:
                if not result:
                    stop = True
                    break
                pages.extend(result)
                if len(result) < CHUNK_PAGES:
                    stop = True
                    break
            if stop:
                break
            chunk += _BATCH
    return pages
