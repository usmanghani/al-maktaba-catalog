"""Typed page text for Hanafi Maktaba books (hanafimaktaba.pages.dev).

The site serves each text book as HTML chunks ``lib/<key>/c<N>.js`` that call
``LIB.onChunk("<key>", N, [pageHtml, ...])``. Chunks are numbered from 0 until
the first missing chunk. This module fetches them and returns one plain-text
string per page, in page order.
"""
from __future__ import annotations

import html
import json
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional

SITE = "https://hanafimaktaba.pages.dev/"
USER_AGENT = "Mozilla/5.0 (compatible; AlMaktabaCatalog/1.0; +https://github.com/usmanghani/al-maktaba-catalog)"
_CHUNK = re.compile(r'LIB\.onChunk\(\s*"([^"]+)"\s*,\s*\d+\s*,\s*(\[.*\])\s*\)', re.S)
_BATCH = 8
_MAX_CHUNKS = 800  # ~20,000 pages; the largest site book is ~11,290 pages


def _chunk(key: str, index: int) -> Optional[List[str]]:
    url = f"{SITE}lib/{urllib.parse.quote(key, safe='')}/c{index}.js"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = resp.read().decode("utf-8", "replace")
    except Exception:
        return None
    match = _CHUNK.search(body)
    if not match or match.group(1) != key:
        return None
    try:
        pages = json.loads(match.group(2))
    except ValueError:
        return None
    return pages if isinstance(pages, list) else None


def html_to_text(raw: str) -> str:
    text = str(raw or "")
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(?:p|div|li|h[1-6]|tr|td|th)>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text)


def fetch_pages(key: str) -> List[str]:
    pages: List[str] = []
    index = 0
    with ThreadPoolExecutor(max_workers=_BATCH) as pool:
        while index < _MAX_CHUNKS:
            batch = list(range(index, index + _BATCH))
            results = list(pool.map(lambda i: _chunk(key, i), batch))
            stop = False
            for result in results:
                if result is None:
                    stop = True
                    break
                pages.extend(html_to_text(str(p)) for p in result)
            if stop:
                break
            index += _BATCH
    return pages
