"""Kitabosunnat (kitabosunnat.com, Mohaddis library): Urdu books listed on the site's "latest books"
pages, 25 a page, newest first. Each card gives the title, author, subject tags, cover and book page.
The PDF address is only on the book's own page, so those pages are read for new books only and the
address is kept in a cache (.cache/kitabosunnat.json, restored between runs by GitHub Actions).

The site is an Ahl-e-Hadith library: a book whose author is not in data/authors.csv is labelled
ahlehadith from the site (see harvest.py)."""
import json
import os
import re
import time
import urllib.parse

from .common import get, pmap

SITE = "https://kitabosunnat.com"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CACHE = os.path.join(ROOT, ".cache", "kitabosunnat.json")
MAX_PAGES = int(os.environ.get("KOS_MAX_PAGES", "600"))
PDF_FETCH_LIMIT = int(os.environ.get("KOS_PDF_LIMIT", "1500"))  # book pages read per run
CAT_PAGE_BUDGET = int(os.environ.get("KOS_CAT_PAGES", "450"))  # section listing pages read per run
# subject tags that mark a madrasa syllabus (darsi) book
DARSI_TAGS = ("nisabi-kutub",)
# the site's main sections, used for the fann when the title and tags name none
SECTION_FANN = [
    ("Tafaseere-Quran", "tafsir"), ("quran-aor-ulumulquran", "quran"), ("hadith-aur-uloom-e-hadith", "hadith"),
    ("asool-e-fiqh", "usul_fiqh"), ("fiqh-o-asool-e-fiqh", "fiqh"), ("ibadaat-o-mumlaat", "fiqh"),
    ("zakat-w-sadqat", "fiqh"), ("halal-w-haram", "fiqh"), ("darul-iftaa", "fatawa"), ("aqeedah-o-manhaj", "aqaid"),
    ("islam-aur-tasawwuf", "tasawwuf"), ("akhlaq-w-adab", "tasawwuf"), ("seerat", "seerah"), ("tareekh", "tareekh"),
    ("ghazwat", "tareekh"), ("nahaw-w-saraf", "nahw"), ("grammer", "nahw"), ("mantaq-w-balagha", "mantiq"),
    ("islam-aur-falsfa", "mantiq"), ("zaban-o-adab", "lugha"),
]


def _text(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def parse_list(html):
    """Book cards of one listing page."""
    out = []
    for b in html.split("horizontal-book-box-main")[1:]:
        num = re.search(r'horizontal-book-lable">\s*<span>\d+</span>\s*#(\d+)', b)
        link = re.search(r'<h2><a href="([^"]+)">([^<]+)', b)
        if not num or not link:
            continue
        author = re.search(r'مصنف : <a href="[^"]*">([^<]*)', b)
        cover = re.search(r'<img src="([^"]+)"', b)
        pages = re.search(r"صفحات:(\d+)", b)
        views = re.search(r"مشاہدات:\s*(\d+)", b)
        year = re.search(r"\(\S+ \d+ \S+ (\d{4})ء\)", b)
        publisher = re.search(r'ناشر : <a href="[^"]*">([^<]*)', b)
        tags = [(u.split("/kutub-library/", 1)[-1].replace("kutub-library/", ""), _text(l))
                for u, l in re.findall(r'<li><a href="([^"]+)" class="gradAll">([^<]+)', b)]
        out.append({
            "num": num.group(1),
            "page": link.group(1),
            "title": _text(link.group(2)),
            "author": _text(author.group(1)) if author else "",
            "cover": cover.group(1) if cover and "placeholder" not in cover.group(1) else "",
            "pages": pages.group(1) if pages else "",
            "views": int(views.group(1)) if views else 0,
            "year": year.group(1) if year else "",
            "publisher": _text(publisher.group(1)) if publisher else "",
            "tags": tags,
        })
    return out


def pdf_of(page_url):
    """PDF address from a book page ("" when the page gives none)."""
    html = get(page_url)
    m = re.search(r"download-book-pdf\?url=([^\"'& ]+)", html)
    if m:
        url = urllib.parse.unquote_plus(urllib.parse.unquote(m.group(1)))
        if url.startswith("https://books.kitabosunnat.com/"):
            return urllib.parse.quote(url, safe=":/")
    return ""


def load_cache():
    """{"pdf": {num: address}, "cards": {num: card}}; older caches held only the PDF addresses."""
    try:
        with open(CACHE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {"pdf": {}, "cards": {}}
    if not isinstance(data.get("pdf"), dict):
        data = {"pdf": data, "cards": {}}
    data.setdefault("cards", {})
    return data


def _get_slow(url):
    """One page, read slowly: the site answers 404 when pages are asked for too fast."""
    for wait in (0.7, 15):
        time.sleep(wait)
        html = get(url, tries=1)
        if html:
            return html
    return ""


def _list_page(n):
    return _get_slow(f"{SITE}/latest-books" + (f"?page={n}" if n > 1 else ""))


def _last_page(html, base):
    nums = [int(x) for x in re.findall(re.escape(base) + r"\?page=(\d+)", html)]
    return max(nums or [1])


def harvest():
    cache = load_cache()
    cards = dict(cache["cards"])
    first = _list_page(1)
    last = min(_last_page(first, f"{SITE}/latest-books"), MAX_PAGES)
    misses = 0
    for n in range(1, last + 1):  # newest books first; the site stops answering after about 50 pages
        found = parse_list(first if n == 1 else _list_page(n))
        misses = 0 if found else misses + 1
        for c in found:
            cards[c["num"]] = c
        if misses >= 3:
            print(f"  kitabosunnat: latest-books listing stopped at page {n}")
            break
    # the rest of the catalogue through the subject sections, a part each run (position kept in the cache)
    books = {c["page"] for c in cards.values()}
    cats = sorted(set(u for u in re.findall(r'href="(https://kitabosunnat\.com/kutub-library/[^"#?]+)"', first)) - books)
    pos, budget = cache.get("cat_pos", 0) % max(len(cats), 1), CAT_PAGE_BUDGET
    done = 0
    while cats and budget > 0 and done < len(cats):
        base = cats[pos]
        html = _get_slow(base)
        budget -= 1
        pages, miss = [html], 0
        for n in range(2, min(_last_page(html, base), MAX_PAGES) + 1):
            if budget <= 0:
                break
            h = _get_slow(f"{base}?page={n}")
            budget -= 1
            miss = 0 if h else miss + 1
            pages.append(h)
            if miss >= 3:
                break
        for h in pages:
            for c in parse_list(h):
                old = cards.get(c["num"])
                if old:  # keep every subject tag seen for the book
                    c["tags"] = old["tags"] + [t for t in c["tags"] if t not in old["tags"]]
                cards[c["num"]] = c
        pos, done = (pos + 1) % len(cats), done + 1
    cache["cat_pos"] = pos
    cache["cards"] = cards
    print(f"  kitabosunnat: {len(cards)} books known; read {done} of {len(cats)} sections this run")
    todo = [c for c in cards.values() if c["num"] not in cache["pdf"]][:PDF_FETCH_LIMIT]
    for c, pdf in zip(todo, pmap(lambda c: pdf_of(c["page"]), todo, workers=4)):
        if pdf:
            cache["pdf"][c["num"]] = pdf
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    print(f"  kitabosunnat: read {len(todo)} book pages; {len(cache['pdf'])} PDF addresses known")
    out = []
    for c in cards.values():
        tag_slugs = " ".join(s for s, _ in c["tags"])
        out.append({
            "id": "kitabosunnat:" + c["num"],
            "title": c["title"],
            "alt_title": "",
            "author": c["author"],
            "genre": " ".join(l for _, l in c["tags"]),
            "tags": tag_slugs,
            "description": c["publisher"],
            "cover": c["cover"].replace("_thumb.", ".") if c["cover"] else "",
            "page": c["page"],
            "reader": "",
            "pdf": cache["pdf"].get(c["num"], ""),
            "lang": "ur",
            "year": c["year"],
            "views": c["views"],
            "darsiyat": any(t in tag_slugs for t in DARSI_TAGS),
            "classical_unknown": True,
            "fann_hint": next((f for key, f in SECTION_FANN if key.lower() in tag_slugs.lower()), ""),
        })
    return out
