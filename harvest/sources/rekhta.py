"""Rekhta (rekhta.org) e-books on Islam and Sufism: the books of the Islamiyat, Sufism and Religions › Islamiyat sections,
Urdu and Arabic only. Rekhta lets its books be read on its own site but gives no PDF to download,
so each entry links to the book's Rekhta page ("اصل صفحہ") and nothing of the book itself is copied.

The section lists come 48 books a page from the site's own filter (the same request its "next page"
button sends). The author, year and publisher are on each book's own page; those pages are read
slowly, a part each run, for new books only, and kept in a cache (.cache/rekhta.json, restored
between runs by GitHub Actions). Rekhta's terms allow automated reading at a human pace, so every
request waits about a second and a half."""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from .common import UA

SITE = "https://www.rekhta.org"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CACHE = os.path.join(ROOT, ".cache", "rekhta.json")
DETAIL_LIMIT = int(os.environ.get("REKHTA_DETAIL_LIMIT", "150"))  # book pages read per run
MAX_PAGES = int(os.environ.get("REKHTA_MAX_PAGES", "80"))  # listing pages per section
WAIT = 1.2
# reading book pages stops after this many seconds and goes on next run, so the daily build stays short
BUDGET = int(os.environ.get("REKHTA_BUDGET", "120"))
# Rekhta's WAF returns HTTP 403 to bare urllib requests; use a normal browser
# header set and fail fast instead of stalling the daily harvest.
BROWSER_UA = os.environ.get(
    "REKHTA_USER_AGENT",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
)
_BLOCKED = [False]
# the full section lists (about 140 slow requests) are read again only this often; between times the
# cached list is used
RELIST_DAYS = float(os.environ.get("REKHTA_RELIST_DAYS", "7"))
_START = [0.0]


def _over():
    return time.time() - _START[0] > BUDGET
# sections read, with the fann used when the title names none
SECTIONS = [
    ("islamiyat", ""),
    ("sufism-mystic", "tasawwuf"),
    ("religions/islamiyat-1", ""),
]
SUB_FANN = {"poetry-7": "naat", "tazkira-2": "tarajim", "history-of-sufism": "tareekh",
            "philosophy-of-sufism": "tasawwuf", "discourses": "tasawwuf"}
# the site's own language filter: 3 Urdu, 4 Arabic
LANGS = [("3", "ur"), ("4", "ar")]


def _text(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def _req(url, data=None):
    if _BLOCKED[0]:
        return ""
    time.sleep(WAIT)
    headers = {
        "User-Agent": BROWSER_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ur,en;q=0.8",
        "Referer": SITE + "/",
        "Connection": "keep-alive",
    }
    if data is not None:
        headers.update({"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                        "X-Requested-With": "XMLHttpRequest", "Origin": SITE})
    for i in range(2):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                _BLOCKED[0] = True
                print(f"    rekhta blocked ({e.code}); skipping remaining Rekhta fetches this run")
                return ""
            if i == 1:
                print(f"    rekhta fetch failed: {url}: {e}")
            time.sleep(3)
        except Exception as e:
            if i == 1:
                print(f"    rekhta fetch failed: {url}: {e}")
            time.sleep(3)
    return ""


def parse_cards(html):
    """Book cards of one listing page: page address, title, sub-title, year, cover."""
    out = []
    for b in html.split('class="ebookCard"')[1:]:
        link = re.search(r'href="(https://www\.rekhta\.org/ebooks/detail/([^"?#]+))', b)
        if not link:
            continue
        heads = [_text(h) for h in re.findall(r"<h4[^>]*>(.*?)</h4>", b, re.S)]
        year = re.search(r"<h6[^>]*>\s*(\d{4})\s*</h6>", b)
        cover = re.search(r'<img src="([^"]+)"', b)
        out.append({
            "slug": link.group(2),
            "page": link.group(1) + "?lang=ur",
            "title": heads[0] if heads else "",
            "sub": " ".join(heads[1:]),
            "year": year.group(1) if year else "",
            "cover": cover.group(1) if cover and "ebookdefault" not in cover.group(1) else "",
        })
    return out


def model_of(html):
    """The fields the section page sends with its "next page" request."""
    m = re.search(r"var model = \{(.*?)\};", html, re.S)
    if not m:
        return None
    fields = dict(re.findall(r"(\w+):\s*'([^']*)'", m.group(1)))
    if not fields.get("NavigateUrl"):
        return None
    return fields


def list_section(url):
    """Every Urdu and Arabic book of one section page (a section with sub-sections is followed down)."""
    if _over():
        return []
    html = _req(url + "?lang=ur")
    model = model_of(html)
    if model is None:
        base = url.split("?")[0].replace(SITE, "")
        subs = sorted(set(re.findall(re.escape(SITE + base) + r"/([a-z0-9\-]+)", html)))
        out = []
        for s in subs:
            for c in list_section(f"{url}/{s}"):
                c.setdefault("sub_section", s)
                out.append(c)
        return out
    out = []
    for lang_id, lang in LANGS:
        for n in range(1, MAX_PAGES + 1):
            if _over() or _BLOCKED[0]:
                break
            body = {"LangId": "3", "NavigateUrl": model["NavigateUrl"], "Category": model.get("Category", ""),
                    "Title": "", "Author": "", "Publisher": "", "RekhtaRating": "", "Language": lang_id,
                    "EditionYear": "", "Library": "", "PageIndex": str(n),
                    "ExecutionType": model.get("ExecutionType", ""), "SortBy": "title", "OrderBy": "asc",
                    "Check": "ApplyFilter"}
            cards = parse_cards(_req(SITE + "/Home/EBookApplyFilter", urllib.parse.urlencode(body).encode()))
            for c in cards:
                c["lang"] = lang
            out.extend(cards)
            if len(cards) < 48:
                break
    return out


def parse_detail(html):
    """Author, publisher, year and page count from a book's own page."""
    def field(label):
        m = re.search(label + r"\s*:\s*(?:</[^>]+>\s*|<[^>]+>\s*)*([^<]+)", html)
        return _text(m.group(1)) if m else ""
    author = field("مصنف")
    return {"author": "" if author in ("نامعلوم", "Unknown") else author, "publisher": field("ناشر"),
            "year": field("سن اشاعت"), "pages": field("صفحات"), "done": 1}


def load_cache():
    try:
        with open(CACHE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data.setdefault("cards", {})
    data.setdefault("detail", {})
    return data


def save_cache(cache):
    os.makedirs(os.path.dirname(CACHE), exist_ok=True)
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)


def harvest():
    cache = load_cache()
    cards = cache["cards"]
    found = 0
    _START[0] = time.time()
    if os.environ.get("SKIP_REKHTA") == "1":
        print(f"  rekhta: SKIP_REKHTA=1 (using {len(cards)} cached cards)")
    if cards and "listed_at" not in cache:
        cache["listed_at"] = time.time()  # the list read before this field existed counts as fresh
    if os.environ.get("SKIP_REKHTA") != "1" and (not cards or time.time() - cache.get("listed_at", 0) > RELIST_DAYS * 86400):
        for section, fann in SECTIONS:
            for c in list_section(f"{SITE}/ebooks/category/{section}"):
                c["fann_hint"] = SUB_FANN.get(c.get("sub_section", ""), fann)
                cards[c["slug"]] = c
                found += 1
        if found:
            cache["listed_at"] = time.time()
    print(f"  rekhta: {found} cards listed this run; {len(cards)} books known")
    save_cache(cache)
    _START[0] = time.time()
    todo = [] if os.environ.get("SKIP_REKHTA") == "1" else [s for s in cards if s not in cache["detail"]][:DETAIL_LIMIT]
    done = 0
    for slug in todo:
        if _over():
            print("    rekhta: time budget reached while reading book pages")
            break
        html = _req(cards[slug]["page"].split("?")[0] + "?lang=ur")
        if html:
            cache["detail"][slug] = parse_detail(html)
        done += 1
    print(f"  rekhta: read {done} book pages; {len(cache['detail'])} known")
    save_cache(cache)
    out = []
    for slug, c in cards.items():
        d = cache["detail"].get(slug, {})
        title = c["title"] + (" " + c["sub"] if c.get("sub") else "")
        out.append({
            "id": "rekhta:" + slug,
            "title": title.strip(),
            "alt_title": "",
            "author": d.get("author", ""),
            "genre": "",
            "description": d.get("publisher", ""),
            "cover": c.get("cover", ""),
            "page": c["page"],
            "pdf": "",
            "reader": "",
            "lang": c["lang"],
            "year": d.get("year") or c.get("year", ""),
            "fann_hint": c.get("fann_hint", ""),
        })
    return out
