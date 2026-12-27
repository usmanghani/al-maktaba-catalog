"""Mawsua al-Hanafiyya (mawsua.com): a Hanafi digital library of 2,380 books.

The home page embeds the whole catalogue in its Next.js flight payload:
``{"categories":[{"name": ..., "books":[{"id": 40929, "title": ..., ...}]}]}``
(a book can appear under several category folders; ids are unique). Book pages
live at ``/book/<id>`` and the full typed text is served page by page by
``/api/books/<id>/pages?chunk=N`` (40 pages per chunk); no PDFs are offered.
"""
import json
import re

from .common import get

SITE = "https://www.mawsua.com/"
LABEL = "موسوعة الحنفية"

DISCIPLINE_FANN = {
    "fiqh": "fiqh",
    "tarajim": "tarajim",
    "aqida": "aqaid",
    "hadith": "hadith",
    "usul": "usul_fiqh",
    "tasawwuf": "tasawwuf",
    "adab_ilm": "lugha",
    "qawaid": "fiqh",
    "lugha": "lugha",
    "khilaf": "fiqh",
    "tafsir": "tafsir",
}


def _rsc_text(page):
    """Decode the server-rendered Next.js flight chunks into plain JSON-ish text."""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', page or "", re.S)
    out = []
    for chunk in chunks:
        try:
            out.append(json.loads('"' + chunk + '"'))
        except ValueError:
            out.append(chunk)
    return "".join(out)


def books_from_page(page):
    """Extract the unique catalogue book objects from the home page's flight data."""
    text = _rsc_text(page)
    marker = '"categories":'
    idx = text.find(marker)
    if idx < 0:
        return []
    start = text.find("[", idx + len(marker) - 1)
    if start < 0:
        return []
    try:
        categories, _ = json.JSONDecoder().raw_decode(text, start)
    except ValueError:
        return []
    books = {}
    for category in categories if isinstance(categories, list) else []:
        if not isinstance(category, dict):
            continue
        for book in category.get("books") or []:
            if isinstance(book, dict) and book.get("id") is not None:
                books.setdefault(book["id"], book)
    return list(books.values())


def fann_of(book):
    discipline = str(book.get("discipline") or "").strip()
    if discipline in DISCIPLINE_FANN:
        return DISCIPLINE_FANN[discipline]
    category = str(book.get("categoryName") or "")
    if "الفتاوى" in category or "فتاوى" in (book.get("title") or ""):
        return "fatawa"
    if "أصول" in category:
        return "usul_fiqh"
    if "تراجم" in category:
        return "tarajim"
    if "التصوف" in category:
        return "tasawwuf"
    if "التاريخ" in category:
        return "tareekh"
    if category in ("المذهب الحنفي", "متون الحنفية") or "مكتبة" in category or "الخلاف" in category:
        return "fiqh"
    return "other"


def parse(books):
    out = []
    for book in books or []:
        if not isinstance(book, dict) or book.get("id") is None:
            continue
        title = str(book.get("title") or "").strip()
        if not title:
            continue
        book_id = str(book["id"])
        page = f"{SITE}book/{book_id}"
        author = str(book.get("authorName") or book.get("authorShort") or "").strip()
        notes = " — ".join(x for x in (
            str(book.get("publisher") or "").strip(),
            str(book.get("muhaqqiq") or "").strip(),
        ) if x)
        out.append({
            "id": f"mawsua:{book_id}",
            "title": title,
            "alt_title": "",
            "author": author,
            "fann": fann_of(book),
            "genre": str(book.get("categoryName") or "").strip(),
            "description": notes[:600],
            "cover": "",
            "page": page,
            "pdf": "",
            "reader": page,
            "lang": "ar",
            "year": "",
        })
    return out


def harvest():
    page = get(SITE, timeout=60)
    if not page:
        return []
    books = books_from_page(page)
    records = parse(books)
    print(f"  mawsua: {len(records)} books")
    return records
