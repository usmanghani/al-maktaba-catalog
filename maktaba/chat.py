"""Agent-friendly library guide / chat backend.

A deterministic, tool-driven assistant that can be used from the website chat
panel or programmatically via POST /api/chat. It covers guided subject tours,
catalog/full-library search, book sections, page excerpts, reading actions,
text downloads, daily audiobook excerpts, and stats.
"""
from __future__ import annotations

import re
import sqlite3
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

from maktaba import podcast, text as textlib

FANNS = {
    "quran": "Quranic sciences",
    "tafsir": "Tafsir",
    "hadith": "Hadith",
    "sharh_hadith": "Hadith commentaries",
    "usul_hadith": "Hadith sciences",
    "fiqh": "Fiqh",
    "usul_fiqh": "Usul al-Fiqh",
    "fatawa": "Fatawa",
    "aqaid": "Aqeedah",
    "tasawwuf": "Tasawwuf",
    "seerah": "Seerah",
    "tareekh": "History",
    "tarajim": "Biographies",
    "azkar": "Duas & adhkar",
    "adab": "Adab & manners",
}
FANN_ALIASES = {
    "aqeedah": "aqaid", "aqida": "aqaid", "creed": "aqaid",
    "sufism": "tasawwuf", "spiritual": "tasawwuf",
    "history": "tareekh", "biography": "tarajim", "biographies": "tarajim",
    "prayer": "fiqh", "salah": "fiqh", "namaz": "fiqh", "worship": "fiqh",
    "quran": "quran", "qur'an": "quran", "tafseer": "tafsir",
    "hadith": "hadith", "hadis": "hadith", "hadees": "hadith",
}
TOUR_ORDER = ["tafsir", "hadith", "fiqh", "aqaid", "tasawwuf", "seerah", "tareekh", "tarajim"]
STOPWORDS = {
    "the", "a", "an", "of", "in", "on", "about", "book", "books", "read", "open",
    "find", "search", "for", "me", "please", "from", "download", "sections", "section",
    "chapters", "chapter", "pages", "page", "show", "give", "some", "what", "do", "you",
    "have", "is", "are", "to", "and", "or", "with", "this", "that", "can", "i", "my",
}


def _actions_book(book: Dict[str, Any], lang: str, readable: bool, label_prefix: str = "") -> List[Dict[str, Any]]:
    title = str(book.get("title") or book.get("book_id") or "Untitled")
    short = title if len(title) <= 46 else title[:43].rstrip() + "…"
    actions: List[Dict[str, Any]] = []
    if readable:
        actions.append({
            "label": f"{label_prefix}Read {short}",
            "kind": "reader", "lang": lang,
            "book_id": book.get("book_id"), "page": 1,
        })
        actions.append({
            "label": f"Details: {short}",
            "kind": "book", "lang": lang, "book_id": book.get("book_id"),
        })
    else:
        actions.append({
            "label": f"Search “{short}”",
            "kind": "search", "query": title, "lang": lang,
        })
    return actions


def _library_search(library: Any, lang: str, q: str, limit: int = 5) -> List[Dict[str, Any]]:
    if not getattr(library, "available", False):
        return []
    tokens = [t for t in re.findall(r"[\w\u0600-\u06FF\u0900-\u097F]+", q.lower()) if t not in STOPWORDS][:6]
    if not tokens:
        return []
    where = " AND ".join("(lower(title) LIKE ? OR lower(coalesce(author,'')) LIKE ?)" for _ in tokens)
    params: List[Any] = []
    for token in tokens:
        like = f"%{token}%"
        params.extend([like, like])
    sql = (
        f"SELECT lang, book_id, title, author, fann, source, page_count, content_source, s3_prefix, original_key "
        f"FROM library WHERE lang = ? AND {where} ORDER BY ingested_at DESC LIMIT ?"
    )
    try:
        con = sqlite3.connect(f"file:{library.db_path}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(sql, [lang] + params + [limit])]
        con.close()
        return rows
    except Exception:
        return []


def _library_all(library: Any, lang: str, limit: int = 500) -> List[Dict[str, Any]]:
    if not getattr(library, "available", False):
        return []
    try:
        con = sqlite3.connect(f"file:{library.db_path}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        rows = [dict(r) for r in con.execute(
            "SELECT lang, book_id, title, author, fann, source, page_count, content_source "
            "FROM library WHERE lang = ? ORDER BY ingested_at DESC LIMIT ?", (lang, limit)
        )]
        con.close()
        return rows
    except Exception:
        return []


def _clean_q(message: str, words: List[str]) -> str:
    low = message.lower()
    for word in words:
        low = re.sub(r"\b" + re.escape(word) + r"\b", " ", low)
    return re.sub(r"\s+", " ", low).strip(" ?.!،۔")


def _lang_from_message(message: str, default: str) -> str:
    low = message.lower()
    for code, names in (("ur", ("urdu",)), ("ar", ("arabic",)), ("hi", ("hindi",)), ("en", ("english",))):
        if any(n in low for n in names):
            return code
    return default


def _excerpt(text: str, lang: str, limit: int = 900) -> str:
    cleaned = textlib.clean_page_text(text or "", lang)
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit]
    boundary = max(cut.rfind("۔"), cut.rfind("."), cut.rfind("?"), cut.rfind("؟"), cut.rfind("!"), cut.rfind("।"))
    return (cut[: boundary + 1] if boundary > limit * 0.55 else cut).rstrip() + " …"


def _book_brief(book: Dict[str, Any], readable: bool = False) -> Dict[str, Any]:
    return {
        "lang": book.get("lang"), "book_id": book.get("book_id"),
        "title": book.get("title"), "author": book.get("author"),
        "fann": book.get("fann") or book.get("category"),
        "source": book.get("source"), "page_count": book.get("page_count"),
        "readable": readable,
    }


def _tour_reply(code: str, lang: str, catalog: Any, library: Any) -> Dict[str, Any]:
    title = FANNS.get(code, code.title())
    books: List[Dict[str, Any]] = []
    readable_ids = set()
    try:
        readable_ids = library.keys(lang)
    except Exception:
        pass
    lib_books = [b for b in _library_all(library, lang) if str(b.get("fann") or "") == code and b.get("book_id") in readable_ids]
    seen = set()
    for b in lib_books:
        key = (b.get("lang"), b.get("book_id"))
        if key in seen:
            continue
        seen.add(key)
        books.append(dict(b, readable=True))
        if len(books) >= 3:
            break
    try:
        cat_book = catalog.search(lang=lang, fann=code, limit=6)
        for b in cat_book.get("books", []):
            if b.get("book_id") in readable_ids:
                b = dict(b, readable=True)
            if (lang, b.get("book_id")) in seen:
                continue
            seen.add((lang, b.get("book_id")))
            books.append(b)
            if len(books) >= 4:
                break
    except Exception:
        pass
    actions: List[Dict[str, Any]] = []
    for b in books[:3]:
        readable = b.get("book_id") in readable_ids
        actions.extend(_actions_book(b, lang, readable))
    follow = [
        f"Search inside {title}",
        "Recommended next tour",
        "Today's audiobook",
    ]
    reply = (
        f"Guided tour: {title}\n"
        f"This tour introduces key {title.lower()} books in the {lang.upper()} collection. "
        "Use the actions below to open a readable copy or search the catalog. "
        "You can also ask: “read page 1 of <book>”, “show sections of <book>”, or “download pages 1–20 of <book>”."
    )
    if not books:
        reply = (
            f"Guided tour: {title}\nI could not find an indexed title for this subject yet. "
            f"Try searching the catalog for “{title}” or switch language."
        )
    return {
        "reply": reply, "intent": "tour", "tour": title,
        "books": [_book_brief(b, b.get("book_id") in readable_ids) for b in books[:4]],
        "actions": actions, "quick_replies": follow,
    }


def _find_best_book(library: Any, lang: str, message: str) -> Optional[Dict[str, Any]]:
    hits = _library_search(library, lang, message, limit=8)
    if hits:
        return hits[0]
    # Try a narrower phrase if the message was verbose.
    tokens = [t for t in re.findall(r"[\w\u0600-\u06FF\u0900-\u097F]+", message.lower()) if t not in STOPWORDS]
    for tok in sorted(tokens, key=len, reverse=True)[:4]:
        if len(tok) < 4:
            continue
        hits = _library_search(library, lang, tok, limit=3)
        if hits:
            return hits[0]
    return None


def _page_range(message: str, page_count: int) -> tuple[int, int]:
    match = re.search(r"(?:pages?|page\s+no\.?|safha|safhah)\s*[:\-]?\s*(\d+)(?:\s*(?:-|to|through|تا)\s*(\d+))?", message, re.I)
    if match:
        start = max(1, min(int(match.group(1)), page_count))
        end = int(match.group(2)) if match.group(2) else start
        return start, max(start, min(end, page_count))
    match = re.search(r"\b(\d+)\s*(?:-|to)\s*(\d+)\b", message)
    if match:
        start = max(1, min(int(match.group(1)), page_count))
        end = max(start, min(int(match.group(2)), page_count))
        return start, end
    return 1, page_count


def handle_chat(
    message: str,
    lang: str,
    catalog: Any,
    library: Any,
    history: Optional[List[Dict[str, Any]]] = None,
    base_url: str = "",
) -> Dict[str, Any]:
    message = re.sub(r"\s+", " ", (message or "").strip())[:2000]
    if not message:
        return {
            "reply": "Ask me to guide you through a subject, find a book, read a page, show sections, or download pages.",
            "intent": "empty", "actions": [], "quick_replies": ["Guide me through Fiqh", "Search for prayer", "Today's audiobook"],
        }
    low = message.lower()
    lang = _lang_from_message(message, lang if lang in ("ur", "ar", "en", "hi") else "ur")
    common_quick = ["Guide me through Fiqh", "Guide me through Hadith", "Find a book about prayer", "Today's audiobook"]

    # --- guided tours ---
    tour_code = None
    for alias, code in FANN_ALIASES.items():
        if alias in low:
            tour_code = code
            break
    if not tour_code:
        for code in FANNS:
            if code.replace("_", " ") in low:
                tour_code = code
                break
    if ("tour" in low or "guide" in low or "introduce" in low) and tour_code:
        return _tour_reply(tour_code, lang, catalog, library)
    if low in ("guide me", "start tour", "guided tour", "help", "what can you do", "help me"):
        actions = [
            {"label": f"Tour: {FANNS[code]}", "kind": "chat", "message": f"Guide me through {FANNS[code].lower()}"}
            for code in TOUR_ORDER[:4]
        ]
        return {
            "reply": (
                "I’m your library guide. I can:\n"
                "• run guided tours of subjects (Tafsir, Hadith, Fiqh, Aqeedah, Seerah…)\n"
                "• find books by title/author and search inside readable copies\n"
                "• read pages or show sections/chapters of a book\n"
                "• download a full book or a page range as text\n"
                "• open today’s audiobook excerpt or reading\n\n"
                "Pick a tour or type a book title."
            ),
            "intent": "help", "actions": actions, "quick_replies": common_quick,
        }

    # --- daily audiobook / reading ---
    if any(k in low for k in ("today", "daily", "audiobook", "audio book", "listen")):
        try:
            reading = podcast.daily_reading(catalog, library, lang=lang)
            book = reading.get("book") or {}
            title = book.get("title") or "Today's reading"
            text = _excerpt(str(reading.get("text") or ""), lang, 700)
            actions = []
            if book.get("book_id"):
                actions.append({"label": "Open today's reading", "kind": "reader", "lang": lang, "book_id": book.get("book_id"), "page": reading.get("page") or 1})
            actions.append({"label": "Back to daily audiobook panel", "kind": "daily"})
            return {
                "reply": f"Today's audiobook excerpt — {title}\n\n{text}",
                "intent": "daily", "books": [_book_brief(book, True)],
                "actions": actions,
                "quick_replies": ["Guide me through Tafsir", "Find a book about hadith", "Search inside books"],
            }
        except Exception as exc:
            return {"reply": f"I couldn't load today's reading: {exc}", "intent": "daily", "actions": [], "quick_replies": common_quick}

    # --- stats ---
    if any(k in low for k in ("how many books", "stats", "library size", "count")):
        try:
            total = int((catalog.stats() or {}).get("total_books") or 0)
        except Exception:
            total = 0
        lib_count = library.count()
        return {
            "reply": f"The catalog currently has {total:,} books and our readable library has {lib_count:,} archived books.",
            "intent": "stats", "actions": [{"label": "Browse the catalog", "kind": "browse"}],
            "quick_replies": common_quick,
        }

    # --- read / open / sections / download ---
    wants_download = "download" in low
    wants_sections = any(k in low for k in ("section", "chapter", "contents", "toc", "sections"))
    wants_read = any(k in low for k in ("read", "open page", "show page", "excerpt")) and not wants_download and not wants_sections
    if wants_download or wants_sections or wants_read:
        book = _find_best_book(library, lang, message)
        if not book:
            # Still try catalog search for the title if the user is just asking to read/find.
            query = _clean_q(message, ["read", "open", "show", "sections", "section", "chapters", "chapter", "download", "pages", "page", "of", "the", "book", "please"])
            try:
                res = catalog.search(lang=lang, q=query, limit=5) if query else {"books": []}
            except Exception:
                res = {"books": []}
            books = res.get("books", [])
            if books:
                actions: List[Dict[str, Any]] = []
                for b in books[:4]:
                    actions.extend(_actions_book(b, lang, False))
                return {
                    "reply": f"I found these catalog matches for “{query}”, but they don’t have a readable archived copy yet. Try a downloadable title from the library.",
                    "intent": "search", "books": [_book_brief(b) for b in books[:4]],
                    "actions": actions, "quick_replies": ["Show readable books", "Guide me through Fiqh", "Today's audiobook"],
                }
            return {
                "reply": "Which readable book do you mean? Give me a title or a few words from it, e.g. “sections of the Noble Quran”.",
                "intent": "clarify", "actions": [], "quick_replies": ["Show readable books", "Guide me through Fiqh"],
            }
        title = str(book.get("title") or book.get("book_id"))
        page_count = max(1, int(book.get("page_count") or 1))
        bid = str(book.get("book_id") or "")
        if wants_sections:
            chunk = max(20, min(50, (page_count + 5) // 6))
            actions = []
            for start in range(1, min(page_count, chunk * 6) + 1, chunk):
                end = min(page_count, start + chunk - 1)
                actions.append({"label": f"Read pages {start}–{end}", "kind": "reader", "lang": lang, "book_id": bid, "page": start})
                actions.append({
                    "label": f"Download pages {start}–{end}", "kind": "download",
                    "url": f"/api/download?lang={lang}&id={urllib.parse.quote(bid, safe='')}&from={start}&to={end}&format=txt",
                })
            return {
                "reply": f"“{title}” has {page_count:,} pages. I split it into readable sections below; choose a section to read or download.",
                "intent": "sections", "books": [_book_brief(book, True)],
                "actions": actions,
                "quick_replies": [f"Read page 1 of {title}", "Guide me through Hadith"],
            }
        if wants_download:
            start, end = _page_range(message, page_count)
            base_url = f"/api/download?lang={lang}&id={urllib.parse.quote(bid, safe='')}"
            actions = [
                {"label": f"Download EPUB — pages {start}–{end}", "kind": "download", "url": f"{base_url}&from={start}&to={end}&format=epub"},
                {"label": f"Download text — pages {start}–{end}", "kind": "download", "url": f"{base_url}&from={start}&to={end}&format=txt"},
            ]
            if start == 1 and end == page_count:
                actions.insert(0, {"label": f"Download full PDF — {title}", "kind": "download", "url": f"{base_url}&format=pdf"})
            return {
                "reply": f"Prepared downloads of “{title}”, pages {start}–{end}. Choose EPUB (Apple Books-friendly), text, or the full PDF if available.",
                "intent": "download", "books": [_book_brief(book, True)],
                "actions": actions,
                "quick_replies": [f"Read page {start} of {title}", f"Show sections of {title}"],
            }
        # read a page
        match = re.search(r"pages?\s*(\d+)", low)
        page = max(1, min(int(match.group(1)), page_count)) if match else 1
        page_obj = library.get_page(lang, bid, page)
        text = _excerpt(str((page_obj or {}).get("text") or ""), lang, 850)
        if not text:
            return {
                "reply": f"“{title}” page {page} has no readable extracted text yet. You can still open the reader and try another page.",
                "intent": "read", "books": [_book_brief(book, True)],
                "actions": [{"label": f"Open {title} at page {page}", "kind": "reader", "lang": lang, "book_id": bid, "page": page}],
                "quick_replies": [f"Show sections of {title}", "Today's audiobook"],
            }
        actions = [
            {"label": f"Open {title} at page {page}", "kind": "reader", "lang": lang, "book_id": bid, "page": page},
            {"label": f"Download pages {page}–{min(page + 9, page_count)}", "kind": "download", "url": f"/api/download?lang={lang}&id={urllib.parse.quote(bid, safe='')}&from={page}&to={min(page + 9, page_count)}&format=txt"},
        ]
        if page < page_count:
            actions.append({"label": f"Next: page {page + 1}", "kind": "chat", "message": f"Read page {page + 1} of {title}"})
        return {
            "reply": f"From “{title}”, page {page} of {page_count}:\n\n{text}",
            "intent": "read", "books": [_book_brief(book, True)],
            "actions": actions,
            "quick_replies": [f"Show sections of {title}", "Today's audiobook"],
        }

    # --- general search / find / topic query ---
    query = _clean_q(message, ["find", "search", "look", "for", "books", "book", "about", "on", "any", "show", "me", "please", "in", "library", "catalog"])
    if not query:
        query = _clean_q(message, ["hello", "hi", "salam", "assalamualaikum", "assalamu", "alaikum"])
    fann = None
    for alias, code in FANN_ALIASES.items():
        if alias in low:
            fann = code
            break
    if not query and not fann:
        return {"reply": "What topic or book should I look for? You can also ask me to guide you through a subject.", "intent": "clarify", "actions": [], "quick_replies": common_quick}
    try:
        res = catalog.search(lang=lang, q=query or None, fann=fann, limit=5) if (query or fann) else {"books": []}
    except Exception:
        res = {"books": []}
    books = res.get("books", [])
    readable_keys = set()
    try:
        readable_keys = library.keys(lang)
    except Exception:
        pass
    actions = []
    for b in books[:4]:
        actions.extend(_actions_book(b, lang, b.get("book_id") in readable_keys))
    tour_hit = FANN_ALIASES.get(low.strip().split()[0]) if low.strip() else None
    if not books:
        lb = _library_search(library, lang, message, limit=4)
        for b in lb:
            actions.extend(_actions_book(b, lang, True))
        if lb:
            books = lb
            reply = f"I found {len(lb)} readable archived book(s) matching your description."
        else:
            reply = f"I couldn't find a catalog match for “{query or fann}”. Try another spelling or ask for a guided tour."
    else:
        reply = f"I found {res.get('total', len(books)):,} catalog book(s) for “{query or (FANNS.get(fann or '', fann))}”."
    quick = common_quick
    if fann:
        quick = [f"Guide me through {FANNS.get(fann, fann)}", "Show sections of the first book", "Today's audiobook"]
    return {
        "reply": reply, "intent": "search", "books": [_book_brief(b, b.get("book_id") in readable_keys) for b in books[:5]],
        "actions": actions, "quick_replies": quick,
    }
