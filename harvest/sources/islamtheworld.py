"""Islam the World Religion (islamtheworldreligion.com/books.php): the books of the platform built on
the work of Peer Saien Ghulam Rasool Qasmi, each with a PDF under /admin/files/.

The books page lists every book (cover, Download link, then the title in a heading); its category
pages (?category=...) list the same books by subject, which gives each book's fann where the title
says nothing. Language comes from the title and the PDF name ("Arabic", "arbi", "English")."""
import html
import re
import urllib.parse

from .common import get

SITE = "https://www.islamtheworldreligion.com/"
PAGE = SITE + "books.php"
ARABIC_SCRIPT = re.compile(r"[\u0600-\u06FF]")
# category name on the site -> fann key (None: the title decides)
CATEGORIES = {
    "قرآن و سنت": None,
    "تصوف": "tasawwuf",
    "ردِ قادیانیت": "aqaid",
    "سیرتِ طیبہ": "seerah",
    "english books": None,
    "نعتیہ اور صوفیانہ کلام": "naat",
}


def absolute(u):
    u = urllib.parse.urljoin(PAGE, html.unescape(u).strip())
    return urllib.parse.quote(u, safe=":/%?=&#+,;@!$*'()")


def cards(page):
    """(pdf, title, cover) in page order: each Download link is followed by its book's title heading."""
    out = []
    for m in re.finditer(r'href="([^"]+?\.pdf)"[^>]*>\s*Download', page, re.I):
        pdf = absolute(m.group(1))
        h = re.search(r"<h[2-6][^>]*>(.*?)</h[2-6]>", page[m.end():m.end() + 3000], re.S | re.I)
        title = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", h.group(1)))).strip() if h else ""
        imgs = re.findall(r'<img[^>]+src="([^"]+)"', page[max(0, m.start() - 3000):m.start()], re.I)
        out.append((pdf, title, absolute(imgs[-1]) if imgs else ""))
    return out


def language_of(title, pdf):
    name = urllib.parse.unquote(pdf.rsplit("/", 1)[-1]).lower()
    if re.search(r"\barabic\b", title, re.I) or re.search(r"arabic|arbic|\barbi\b", name):
        return "ar"
    if re.search(r"\benglish\b", title + " " + name, re.I) or not ARABIC_SCRIPT.search(title):
        return "en"
    return "ur"


def harvest():
    page = get(PAGE)
    books = cards(page)
    print(f"  islamtheworld: {len(books)} books")
    fann_of, english = {}, set()
    for cat, fann in CATEGORIES.items():
        for pdf, _, _ in cards(get(PAGE + "?category=" + urllib.parse.quote(cat))):
            if fann:
                fann_of.setdefault(pdf, fann)
            if cat == "english books":
                english.add(pdf)
    out, seen = [], set()
    for pdf, title, cover in books:
        if pdf in seen:
            continue
        seen.add(pdf)
        stem = urllib.parse.unquote(pdf.rsplit("/", 1)[-1])[:-4]
        name = re.sub(r"[-_]*watermark.*$|\s*\(\d+\)$", "", stem, flags=re.I).strip()
        title = title or name
        out.append({
            "id": "itwr:" + re.sub(r"\W+", "-", stem.lower()).strip("-")[:80],
            "title": title,
            "alt_title": name,
            "author": "",
            "genre": "",
            "description": "",
            "fann": fann_of.get(pdf, ""),
            "fann_hint": "",
            "cover": cover,
            "page": PAGE,
            "pdf": pdf,
            "reader": pdf,
            "lang": "en" if pdf in english else language_of(title, pdf),
            "year": "",
        })
    return out
