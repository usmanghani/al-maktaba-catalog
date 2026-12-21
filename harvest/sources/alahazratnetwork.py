"""Alahazrat Network (alahazratnetwork.org): books of Imam Ahmad Raza Khan and others (Urdu, Arabic,
English and Hindi), kept as
WP Download Manager pages listed in wpdmpro-sitemap.xml. Each page gives the title (h1), cover
(og:image), categories and a download link (?wpdmdl=<id>)."""
import html
import re

from .common import get, pmap, sitemap_locs

SITE = "https://www.alahazratnetwork.org"
URDU = re.compile(r"[ٹڈڑںےۓہھگچپژ]")
ARABIC = re.compile(r"[؀-ۿ]")
DEVANAGARI = re.compile(r"[\u0900-\u097f]")
# English titles: plain English words, and none of the Dutch, Punjabi or Persian books the site also keeps
_EN_WORDS = re.compile(r"\b(the|of|and|to|in|on|for|a|an|english|translation|introduction|biography|critique|life|islam|prophet)\b", re.I)
_NOT_EN = re.compile(r"\b(van|de|het|voor|een|en|dutch|punjabi|persian|sindhi|urdu)\b", re.I)


def language_of(title):
    """ur / ar by script, hi for Devanagari, en for an English title, None for any other language."""
    if ARABIC.search(title):
        return "ur" if URDU.search(title) else "ar"
    if DEVANAGARI.search(title):
        return "hi"
    if _EN_WORDS.search(title) and not _NOT_EN.search(title):
        return "en"
    return None


def _meta(page, prop):
    m = re.search(rf'<meta property="{prop}" content="([^"]*)"', page)
    return html.unescape(m.group(1)).strip() if m else ""


def book(url):
    page = get(url)
    if not page:
        return None
    m = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    title = html.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""
    script_lang = language_of(title)
    if not title or script_lang is None:  # Dutch, Roman Urdu etc. are left out
        return None
    cats = [html.unescape(c).strip() for c in re.findall(r'href="[^"]*/download-category/[^"]*"[^>]*>([^<]+)<', page)]
    dl = re.search(r'\?wpdmdl=(\d+)', page)
    if script_lang in ("en", "hi"):
        lang = script_lang
    else:
        lang = "ur" if URDU.search(title) or any("Urdu" in c for c in cats) and not any("Arabic" in c for c in cats) else "ar"
    by_alahazrat = any("Alahazrat" in c or "Fatawa Razaviyyah" in c for c in cats)
    return {
        "id": "alahazratnetwork:" + (dl.group(1) if dl else url.rstrip("/").rsplit("/", 1)[-1][:60]),
        "title": title,
        "alt_title": _meta(page, "og:description")[:200],
        "author": "امام احمد رضا خان" if by_alahazrat else "",
        "genre": " ".join(cats),
        "description": "",
        "cover": _meta(page, "og:image"),
        "page": url,
        "pdf": f"{url.rstrip('/')}/?wpdmdl={dl.group(1)}" if dl else "",
        "reader": url,
        "lang": lang,
        "year": "",
    }


def harvest():
    urls = list(dict.fromkeys(sitemap_locs(get(SITE + "/wpdmpro-sitemap.xml"))))
    print(f"  alahazratnetwork: {len(urls)} download pages")
    return [b for b in pmap(book, urls) if b]
