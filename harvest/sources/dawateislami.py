"""Dawat-e-Islami's book library (Maktaba-tul-Madina, Al-Madina-tul-Ilmiyah): every Urdu, Arabic,
English and Hindi book page is listed in the site's sitemaps; each page carries Book JSON-LD and the PDF link."""
import re

from .common import get, json_ld, pmap, sitemap_locs

SITE = "https://www.dawateislami.net"
MAPS = {"ur": ["/sitemap-books-urdu1.xml", "/sitemap-books-urdu2.xml"], "ar": ["/sitemap-books-العربية1.xml"],
        "en": ["/sitemap-books-english1.xml"], "hi": ["/sitemap-books-hindi1.xml"]}
# books whose own page-by-page reader exists (its first page is listed in the sitemap)
_PAGED = set()
PDF = re.compile(r"https://data2\.dawateislami\.net/Data/Books/Download/+[^\"' ]+?\.pdf")


def book_urls(lang):
    urls = []
    for m in MAPS[lang]:
        for u in sitemap_locs(get(SITE + m, tries=6, timeout=120)):  # the English sitemap is slow to answer
            path = u.split("://", 1)[-1].split("/", 1)[-1].strip("/")
            if path.count("/") == 2 and path.startswith("bookslibrary/"):  # book pages, not chapter pages
                urls.append(u)
            elif path.endswith("/page-1"):
                _PAGED.add(u.rsplit("/", 1)[0].rstrip("/"))
    return list(dict.fromkeys(urls))


def book(url_lang):
    url, lang = url_lang
    page = get(url)
    if not page:
        return None
    ld = json_ld(page) or {}
    if isinstance(ld.get("mainEntity"), dict):  # the Arabic site nests the book inside mainEntity
        ld = ld["mainEntity"]
    title = (ld.get("name") or "").strip()
    if not title:
        return None
    pdf = PDF.search(page)
    author = ld.get("author") or {}
    genre = ld.get("genre") or []
    return {
        "id": "dawateislami:" + url.rstrip("/").rsplit("/", 1)[-1],
        "title": title,
        "alt_title": (ld.get("alternateName") or "").strip(),
        "author": (author.get("name") if isinstance(author, dict) else str(author or "")).strip(),
        "genre": " ".join(genre) if isinstance(genre, list) else str(genre),
        "description": (ld.get("description") or "").strip()[:600],
        "cover": ld.get("image") or "",
        "page": url,
        # the site's own page-by-page reader opens inside our page (its PDFs download instead)
        "reader": url.rstrip("/") + "/page-1" if lang == "ur" or url.rstrip("/") in _PAGED else url,
        "pdf": pdf.group(0) if pdf else "",
        "lang": lang,
        "year": (re.search(r"(\d{4})", ld.get("datePublished") or "") or [None, ""])[1] if ld.get("datePublished") else "",
    }


def harvest():
    out = []
    for lang in MAPS:
        urls = book_urls(lang)
        print(f"  dawateislami {lang}: {len(urls)} book pages")
        out += [b for b in pmap(book, [(u, lang) for u in urls]) if b]
    return out
