"""Alahazrat.net books library: book pages in book-sitemap*.xml, each with title (h1), author link,
category (Urdu / Arabic / English Books) and a PDF behind the site's pdf-proxy."""
import html
import re

from .common import get, pmap, sitemap_locs

SITE = "https://alahazrat.net"


def _clean(s):
    return html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def book(url):
    page = get(url)
    if not page:
        return None
    m = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    title = _clean(m.group(1)) if m else ""
    cats = [_clean(c) for c in re.findall(r'href="[^"]*/book-category/[^"]*"[^>]*>(.*?)</a>', page, re.S)]
    if not title or any("English" in c for c in cats) and not any(("Urdu" in c or "Arabic" in c) for c in cats):
        return None
    author = re.search(r'href="[^"]*/book[-_]author/[^"]*"[^>]*>(.*?)</a>', page, re.S)
    pdf = re.search(r'https?://[^"\' ]*pdf-proxy\.php\?url=[^"\' ]+\.pdf|https?://[^"\' ]+\.pdf', page)
    og = re.search(r'<meta property="og:image" content="([^"]+)"', page)
    cover = og.group(1) if og and "logo" not in og.group(1) else ""
    return {
        "id": "alahazratnet:" + url.rstrip("/").rsplit("/", 1)[-1][:80],
        "title": title,
        "alt_title": "",
        "author": _clean(author.group(1)) if author else "",
        "genre": " ".join(cats),
        "description": "",
        "cover": cover,
        "page": url,
        "pdf": html.unescape(pdf.group(0)) if pdf else "",
        "reader": url,
        "lang": "ar" if any("Arabic" in c for c in cats) and not any("Urdu" in c for c in cats) else "ur",
        "year": "",
    }


def harvest():
    urls = []
    for n in (1, 2, 3):
        urls += sitemap_locs(get(f"{SITE}/book-sitemap{n}.xml"))
    urls = [u for u in dict.fromkeys(urls) if "/books-library/" in u]
    print(f"  alahazratnet: {len(urls)} book pages")
    return [b for b in pmap(book, urls) if b]
