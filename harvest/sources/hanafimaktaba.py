"""Hanafi Maktaba (hanafimaktaba.pages.dev): a static Arabic Hanafi fiqh library.

The site publishes its catalogue in ``lib/catalog.js`` (``window.CAT``), the
downloadable PDFs in ``deploy.js`` (``window.PDFS``), and the typed page text of
each book as HTML chunks under ``lib/<key>/c<chunk>.js``. One catalogue record is
produced per work (the site's own book unit); its ``pdf`` is the first deployed
volume when one exists, and its text is fetched by ``maktaba.hanafi_text``.
"""
import json
import re

from .common import get

SITE = "https://hanafimaktaba.pages.dev/"
CATALOG_JS = SITE + "lib/catalog.js"
DEPLOY_JS = SITE + "deploy.js"


def _js_object(text, name):
    """Parse a JSON object assigned to window.<name>; JS may continue after it."""
    match = re.search(r"window\." + re.escape(name) + r"\s*=\s*", text or "")
    if not match:
        return None
    start = text.find("{", match.end())
    if start < 0:
        return None
    depth = 0
    quote = ""
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = ""
            continue
        if ch in ('"', "'"):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except ValueError:
                    return None
    return None


def _fann(book):
    kind = book.get("kind") or ""
    role = book.get("role") or ""
    title = book.get("nm") or ""
    if kind == "f":
        return "fatawa" if ("فتاوى" in role or "فتاوى" in title) else "fiqh"
    if kind == "h":
        if role in ("شرح", "حاشية", "تخريج") or title.startswith("شرح"):
            return "sharh_hadith"
        return "hadith"
    if kind == "u":
        return "usul_fiqh"
    if kind == "r":
        return "fatawa" if "فتاوى" in title else "fiqh"
    return "other"


def _first_pdf(volumes):
    for item in volumes or []:
        if isinstance(item, list) and len(item) >= 2 and str(item[1]).strip():
            return SITE + str(item[1]).strip().lstrip("/")
    return ""


def parse(catalog_js, deploy_js):
    cat = _js_object(catalog_js, "CAT") or {}
    pdfs = _js_object(deploy_js, "PDFS") or {}
    out = []
    for book in cat.get("books", []):
        if not isinstance(book, dict) or not book.get("key"):
            continue
        key = str(book["key"])
        title = (book.get("nm") or "").strip()
        if not title:
            continue
        page = SITE + "#/b/" + key
        out.append({
            "id": f"hanafimaktaba:{key}",
            "title": title,
            "alt_title": "",
            "author": (book.get("au") or "").strip(),
            "fann": _fann(book),
            "genre": (book.get("role") or "").strip(),
            "description": (book.get("ed") or "").strip()[:600],
            "cover": "",
            "page": page,
            "pdf": _first_pdf(pdfs.get(key) or []),
            "reader": page,
            "lang": "ar",
            "year": "",
        })
    return out


def harvest():
    catalog_js = get(CATALOG_JS)
    deploy_js = get(DEPLOY_JS)
    if not catalog_js or not deploy_js:
        return []
    books = parse(catalog_js, deploy_js)
    print(f"  hanafimaktaba: {len(books)} books")
    return books
