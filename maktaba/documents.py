"""Page-accurate access to archived books.

The archived PDF is the only authority on page numbers.  Text stored at ingest
is page-aligned only for OCR'd books; everything else was split by length, so
its "page 12" is not the PDF's page 12.  This module resolves text per PDF page:

1. stored page OCR (``vlm_ocr`` books and pages transcribed on request),
2. the PDF's own positioned text layer,
3. archive.org's positioned ``_djvu.xml`` for the same PDF.

Text that fails the prose check is withheld so readers see the scan instead of
OCR gibberish.  Results are cached in ``documents.sqlite``.
"""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from maktaba import page_render, text as textlib
from maktaba.page_layout import (
    Block, Line, Word, blocks_from_lines, blocks_from_text, blocks_text, is_rtl, reading_order_score, tidy,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
    lang TEXT NOT NULL, book_id TEXT NOT NULL, original_key TEXT NOT NULL,
    pages INTEGER NOT NULL, aspects TEXT NOT NULL,
    xml_checked REAL, plain_ready INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (lang, book_id)
);
CREATE TABLE IF NOT EXISTS doc_pages (
    lang TEXT NOT NULL, book_id TEXT NOT NULL, page INTEGER NOT NULL,
    source TEXT NOT NULL, quality TEXT NOT NULL, text TEXT NOT NULL, blocks TEXT NOT NULL,
    PRIMARY KEY (lang, book_id, page)
);
CREATE TABLE IF NOT EXISTS doc_plain (
    lang TEXT NOT NULL, book_id TEXT NOT NULL, page INTEGER NOT NULL, text TEXT NOT NULL,
    PRIMARY KEY (lang, book_id, page)
);
CREATE TABLE IF NOT EXISTS transcriptions (created_at REAL NOT NULL, user_id INTEGER NOT NULL);
"""


class _Folding(dict):
    """Folded form of each character, worked out the first time it is seen."""

    _VARIANTS = str.maketrans("يىكةہھۃ", "ییکهههه")

    def __missing__(self, code: int) -> str:
        # Hindi vowels are marks too and must stay; the dot below (nukta) is often left out in print.
        kept = "".join(ch for ch in unicodedata.normalize("NFKD", chr(code)).casefold()
                       if ch != "\u0640" and (unicodedata.category(ch)[0] != "M" or "\u0900" <= ch <= "\u097f" and ch != "\u093c"))
        self[code] = kept.translate(self._VARIANTS)
        return self[code]


class _Spacing(dict):
    """Keeps letters, digits and marks; everything else becomes a space."""

    def __missing__(self, code: int) -> Any:
        self[code] = code if unicodedata.category(chr(code))[0] in "LNM" else " "
        return self[code]


_FOLDING = _Folding()
_SPACING = _Spacing()
_MIRROR = str.maketrans("()[]{}«»", ")(][}{»«")
BOOK_FIELDS = ("lang", "book_id", "title", "author", "fann", "maslak", "century", "source", "source_page", "content_source")
ARCHIVE_PDF = re.compile(r"^https?://(?:www\.)?archive\.org/download/([^/?#]+)/([^?#]+)\.pdf$", re.I)
MAX_XML_BYTES = 80 * 1024 * 1024
XML_RETRY_SECONDS = 7 * 86400
_SOURCE_LABELS = {"pdf": "PDF text layer", "archive": "archive.org OCR", "ocr": "Page OCR", "stored": "Extracted text"}


class TranscriptionUnavailable(RuntimeError):
    pass


def public_book(book: Dict[str, Any]) -> Dict[str, Any]:
    """Book metadata without storage keys."""
    return {k: book.get(k) for k in BOOK_FIELDS}


def fold(text: str) -> str:
    """Case, diacritic and letter-variant insensitive form used for searching."""
    return text.translate(_FOLDING)


def folded_words(text: str) -> List[str]:
    return fold(text).translate(_SPACING).split()


class Documents:
    def __init__(self, library: Any, db_path: str):
        self.library = library
        self.db_path = str(db_path)
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._locks: Dict[Tuple[str, str], threading.Lock] = {}
        self._guard = threading.Lock()
        self._folded: "OrderedDict[Tuple[str, str], Tuple[float, List[Tuple[int, str, str]]]]" = OrderedDict()
        self._fold_lock = threading.Lock()
        with self._connect() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=15)
        con.row_factory = sqlite3.Row
        return con

    def _lock(self, lang: str, book_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault((lang, book_id), threading.Lock())

    # ---- document info ---------------------------------------------------
    def _doc(self, book: Dict[str, Any]) -> Optional[sqlite3.Row]:
        """Cached PDF facts, reading the PDF once.  None when the PDF is unreachable."""
        key = (book["lang"], book["book_id"])
        original = str(book.get("original_key") or "")
        if not original:
            return None
        query = "SELECT * FROM docs WHERE lang=? AND book_id=? AND original_key=?"
        with self._connect() as con:
            row = con.execute(query, (*key, original)).fetchone()
        if row is not None:
            return row
        with self._lock(*key):
            with self._connect() as con:
                row = con.execute(query, (*key, original)).fetchone()
            if row is not None:
                return row
            pdf = page_render.ensure_pdf(book)
            aspects = _page_aspects(pdf) if pdf else []
            if not aspects:
                return None
            with self._connect() as con:
                for table in ("doc_pages", "doc_plain"):
                    con.execute(f"DELETE FROM {table} WHERE lang=? AND book_id=?", key)
                con.execute(
                    "INSERT OR REPLACE INTO docs (lang, book_id, original_key, pages, aspects) VALUES (?,?,?,?,?)",
                    (*key, original, len(aspects), json.dumps(aspects)),
                )
            with self._connect() as con:
                return con.execute(query, (*key, original)).fetchone()

    def info(self, lang: str, book_id: str) -> Optional[Dict[str, Any]]:
        book = self.library.get_book(lang, book_id)
        if not book:
            return None
        doc = self._doc(book)
        pages = int(doc["pages"]) if doc else int(book.get("page_count") or 0)
        return {
            "book": public_book(book), "page_count": pages,
            "aspects": json.loads(doc["aspects"]) if doc else [],
            "image_available": doc is not None,
            "rtl": lang in ("ur", "ar"),
        }

    # ---- page text -------------------------------------------------------
    def page(self, lang: str, book_id: str, page: int) -> Optional[Dict[str, Any]]:
        book = self.library.get_book(lang, book_id)
        if not book:
            return None
        doc = self._doc(book)
        count = int(doc["pages"]) if doc else int(book.get("page_count") or 0)
        if page < 1 or page > count:
            raise ValueError(f"page must be between 1 and {count}")
        content = self._content(book, doc, page)
        ok = content["quality"] == "ok"
        return {
            "book": public_book(book), "page": page, "page_count": count,
            "has_prev": page > 1, "has_next": page < count,
            "text": content["text"] if ok else "", "blocks": content["blocks"] if ok else [],
            "text_ok": ok, "text_quality": content["quality"],
            "text_source": _SOURCE_LABELS.get(content["source"], "") if ok else "",
            "image_available": doc is not None,
            "can_transcribe": doc is not None and content["quality"] != "blank_page"
            and (not ok or content["source"] == "archive"),
        }

    def _content(self, book: Dict[str, Any], doc: Optional[sqlite3.Row], page: int) -> Dict[str, Any]:
        lang, book_id = book["lang"], book["book_id"]
        with self._connect() as con:
            row = con.execute(
                "SELECT source, quality, text, blocks FROM doc_pages WHERE lang=? AND book_id=? AND page=?",
                (lang, book_id, page),
            ).fetchone()
        if row is not None:
            return {**dict(row), "blocks": json.loads(row["blocks"])}
        stored_aligned = book.get("content_source") in ("vlm_ocr", "ocr")
        if stored_aligned or doc is None:
            stored = self.library.get_page(lang, book_id, page) if page <= int(book.get("page_count") or 0) else None
            source = "ocr" if stored_aligned else "stored"
            # Not cached: OCR chunks for this book may still be arriving.
            return _content(blocks_from_text(str((stored or {}).get("text") or "")), source, lang, trusted=stored_aligned)
        pdf = page_render.ensure_pdf(book)
        result = _content(_pdf_page_blocks(pdf, page, lang) if pdf else [], "pdf", lang)
        if result["quality"] != "ok" and self._load_archive_pages(book, doc):
            with self._connect() as con:
                row = con.execute(
                    "SELECT source, quality, text, blocks FROM doc_pages WHERE lang=? AND book_id=? AND page=?",
                    (lang, book_id, page),
                ).fetchone()
            if row is not None:
                return {**dict(row), "blocks": json.loads(row["blocks"])}
        self._store(lang, book_id, [(page, result)])
        return result

    def _store(self, lang: str, book_id: str, pages: List[Tuple[int, Dict[str, Any]]]) -> None:
        with self._connect() as con:
            con.executemany(
                "INSERT OR REPLACE INTO doc_pages (lang, book_id, page, source, quality, text, blocks) VALUES (?,?,?,?,?,?,?)",
                [(lang, book_id, n, c["source"], c["quality"], c["text"], json.dumps(c["blocks"], ensure_ascii=False))
                 for n, c in pages],
            )

    def _load_archive_pages(self, book: Dict[str, Any], doc: sqlite3.Row) -> bool:
        """Import positioned OCR for every page from archive.org, once per book."""
        lang, book_id = book["lang"], book["book_id"]
        with self._lock(lang, book_id):
            with self._connect() as con:
                checked = con.execute("SELECT xml_checked FROM docs WHERE lang=? AND book_id=?", (lang, book_id)).fetchone()
            if checked and checked[0]:
                return time.time() - checked[0] < XML_RETRY_SECONDS and self._has_archive(lang, book_id)
            url = self._archive_xml_url(lang, book_id)
            pages: List[Tuple[int, Dict[str, Any]]] = []
            if url:
                try:
                    with tempfile.TemporaryFile() as fh:
                        _download(url, fh)
                        fh.seek(0)
                        pages = [(n, _content(blocks_from_lines(lines, w, h), "archive", lang))
                                 for n, w, h, lines in _djvu_pages(fh)]
                except (OSError, ValueError, ET.ParseError) as exc:
                    print(f"[documents] archive text unavailable {lang}/{book_id}: {exc}", flush=True)
            # A different page count means the XML describes another file.
            if len(pages) != int(doc["pages"]):
                pages = []
            if pages:
                with self._connect() as con:
                    done = {r[0] for r in con.execute(
                        "SELECT page FROM doc_pages WHERE lang=? AND book_id=? AND quality='ok'", (lang, book_id))}
                self._store(lang, book_id, [p for p in pages if p[0] not in done])
            with self._connect() as con:
                con.execute("UPDATE docs SET xml_checked=? WHERE lang=? AND book_id=?", (time.time(), lang, book_id))
            return bool(pages)

    def _has_archive(self, lang: str, book_id: str) -> bool:
        with self._connect() as con:
            return con.execute(
                "SELECT 1 FROM doc_pages WHERE lang=? AND book_id=? AND source='archive' LIMIT 1", (lang, book_id)
            ).fetchone() is not None

    def _archive_xml_url(self, lang: str, book_id: str) -> Optional[str]:
        with self.library._connect() as con:
            row = con.execute("SELECT source_pdf FROM library WHERE lang=? AND book_id=?", (lang, book_id)).fetchone()
        match = ARCHIVE_PDF.match(str(row["source_pdf"] or "") if row else "")
        return f"https://archive.org/download/{match.group(1)}/{match.group(2)}_djvu.xml" if match else None

    # ---- search ----------------------------------------------------------
    def search(self, lang: str, book_id: str, query: str, limit: int = 50,
               first: int = 1, last: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Find pages containing every query word; page numbers are PDF pages."""
        terms = [t for t in fold(query).split() if t]
        if not terms:
            raise ValueError("missing required parameter: q")
        book = self.library.get_book(lang, book_id)
        if not book:
            return None
        matches: List[Dict[str, Any]] = []
        total = 0
        for page, text, folded in self._searchable_pages(book):
            if page < first or (last is not None and page > last):
                continue
            if not all(t in folded for t in terms):
                continue
            total += 1
            if len(matches) < limit:
                matches.append({"page": page, "snippet": snippet(text, terms)})
        return {"total": total, "matches": matches, "estimated_total": total}

    def _searchable_pages(self, book: Dict[str, Any]) -> List[Tuple[int, str, str]]:
        """Page texts with their folded form; folding a long book on every search is slow."""
        key = (book["lang"], book["book_id"])
        with self._guard:
            cached = self._folded.get(key)
            if cached and cached[0] > time.time():
                self._folded.move_to_end(key)
                return cached[1]
        plain = list(self._plain_pages(book))
        with self._fold_lock:
            pages = [(n, text, fold(text)) for n, text in plain]
        with self._guard:
            self._folded[key] = (time.time() + 600, pages)
            while len(self._folded) > 8:
                self._folded.popitem(last=False)
        return pages

    def _plain_pages(self, book: Dict[str, Any]) -> Iterator[Tuple[int, str]]:
        lang, book_id = book["lang"], book["book_id"]
        doc = None if book.get("content_source") in ("vlm_ocr", "ocr") else self._doc(book)
        if doc is None:
            with self.library._connect() as con:
                rows = con.execute(
                    "SELECT page_no, text FROM library_pages WHERE lang=? AND book_id=? ORDER BY page_no", (lang, book_id)
                ).fetchall()
            return iter([(r[0], re.sub(r"\s+", " ", r[1] or "")) for r in rows])
        if not doc["plain_ready"]:
            pdf = page_render.ensure_pdf(book)
            texts = _pdf_plain(pdf) if pdf else []
            good = sum(1 for t in texts if textlib.prose_quality(t, lang)[0])
            if good * 4 >= max(1, len(texts)):
                with self._connect() as con:
                    con.executemany(
                        "INSERT OR REPLACE INTO doc_plain (lang, book_id, page, text) VALUES (?,?,?,?)",
                        [(lang, book_id, i, t) for i, t in enumerate(texts, 1) if t],
                    )
            else:
                self._load_archive_pages(book, doc)
            with self._connect() as con:
                con.execute("UPDATE docs SET plain_ready=1 WHERE lang=? AND book_id=?", (lang, book_id))
        with self._connect() as con:
            merged = {r[0]: r[1] for r in con.execute(
                "SELECT page, text FROM doc_plain WHERE lang=? AND book_id=?", (lang, book_id))}
            merged.update({r[0]: r[1] for r in con.execute(
                "SELECT page, text FROM doc_pages WHERE lang=? AND book_id=? AND quality='ok'", (lang, book_id))})
        return iter(sorted((n, re.sub(r"\s+", " ", t)) for n, t in merged.items()))

    # ---- on-request OCR --------------------------------------------------
    def transcribe(self, lang: str, book_id: str, page: int, user_id: int, daily_limit: int) -> Optional[Dict[str, Any]]:
        """OCR one page with the vision model and cache it for every reader."""
        current = self.page(lang, book_id, page)
        if current is None or not current["can_transcribe"]:
            return current
        with self._connect() as con:
            used = con.execute("SELECT COUNT(*) FROM transcriptions WHERE created_at > ?", (time.time() - 86400,)).fetchone()[0]
            if used >= daily_limit:
                raise TranscriptionUnavailable("Today's transcription allowance is used up. The original scan is still available.")
            con.execute("INSERT INTO transcriptions VALUES (?, ?)", (time.time(), int(user_id)))
        book = self.library.get_book(lang, book_id)
        image = page_render.ensure_page_image(lang, book_id, page, book)
        if image is None:
            raise TranscriptionUnavailable("The scan for this page could not be loaded.")
        from maktaba import page_parser
        try:
            result = page_parser.parse_image(image, timeout=75, max_attempts=2)
        except (page_parser.OcrConfigError, page_parser.OcrRequestError, OSError) as exc:
            print(f"[documents] transcription failed {lang}/{book_id} p{page}: {exc}", flush=True)
            raise TranscriptionUnavailable("Transcription failed. Please try again.") from exc
        text = str(result.get("text") or "")
        if text.strip() in ("[BLANK]", "[UNREADABLE]", ""):
            quality = "blank_page" if "BLANK" in text else "unreadable_page"
            content = {"source": "ocr", "quality": quality, "text": "", "blocks": []}
        else:
            content = _content(blocks_from_text(text), "ocr", lang, trusted=True)
        self._store(lang, book_id, [(page, content)])
        return self.page(lang, book_id, page)


# ---- helpers ---------------------------------------------------------------
def _content(blocks: List[Block], source: str, lang: str, trusted: bool = False) -> Dict[str, Any]:
    text = blocks_text(blocks)
    check = textlib.text_quality if trusted else textlib.prose_quality
    ok, reason = check(text, lang)
    if trusted and not ok and text and reason.startswith("non_"):
        ok = True  # OCR reports what is printed; a page may be in another script.
    return {"source": source, "quality": "ok" if ok else (reason or "no_text"), "text": text, "blocks": blocks}


def _page_aspects(pdf: Path) -> List[float]:
    """height/width of every page, honouring rotation."""
    try:
        out = subprocess.run(["pdfinfo", "-f", "1", "-l", "100000", str(pdf)],
                             capture_output=True, text=True, errors="replace", timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    sizes = {int(n): (float(w), float(h)) for n, w, h in re.findall(r"^Page\s+(\d+) size:\s+([\d.]+) x ([\d.]+)", out, re.M)}
    rotated = {int(n) for n, deg in re.findall(r"^Page\s+(\d+) rot:\s+(\d+)", out, re.M) if int(deg) % 180}
    aspects = []
    for n in sorted(sizes):
        w, h = sizes[n]
        if n in rotated:
            w, h = h, w
        aspects.append(round(h / w, 3) if w > 0 and h > 0 else 1.414)
    return aspects


def _pdf_page_blocks(pdf: Path, page: int, lang: str) -> List[Block]:
    try:
        raw = subprocess.run(["pdftotext", "-bbox-layout", "-f", str(page), "-l", str(page), "-enc", "UTF-8", str(pdf), "-"],
                             capture_output=True, timeout=40).stdout
        # pdftotext copies control characters from broken fonts into the XML.
        xml = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", raw.decode("utf-8", "replace"))
        start = xml.index("<page ")
        root = ET.fromstring(xml[start:xml.index("</page>", start) + 7])
    except (OSError, ValueError, ET.ParseError, subprocess.TimeoutExpired):
        return []
    lines = []
    for el in root.iter("line"):
        words = [Word(float(w.get("xMin")), float(w.get("xMax")), w.text) for w in el.iter("word") if (w.text or "").strip()]
        if words:
            lines.append(Line(float(el.get("xMin")), float(el.get("yMin")), float(el.get("xMax")), float(el.get("yMax")), words))
    _fix_glyph_order(lines, lang)
    return blocks_from_lines(lines, float(root.get("width")), float(root.get("height")))


def _fix_glyph_order(lines: List[Line], lang: str) -> None:
    """Right-to-left words may arrive in visual (reversed) order; keep the order that reads."""
    words = [w for line in lines for w in line.words if is_rtl(w.text)]
    if not words:
        return
    code = lang if lang in ("ur", "ar") else "ar"
    common = {textlib._normalize_token(w, code) for w in textlib._COMMON_WORDS[code]}
    def score(texts: List[str]) -> int:
        return reading_order_score(" ".join(tidy(t) for t in texts), common, lambda t: textlib._normalize_token(t, code))[0]
    if score([w.text[::-1] for w in words]) <= score([w.text for w in words]):
        return
    for line in lines:
        if is_rtl(" ".join(w.text for w in line.words)):
            for w in line.words:
                # Visual order also stores brackets as drawn, i.e. mirrored.
                w.text = (w.text[::-1] if is_rtl(w.text) else w.text).translate(_MIRROR)
    # Vowel marks drawn as separate glyphs land on the wrong letter; plain
    # letters read better than misplaced vowels.
    if any(not tidy(w.text).strip() or _is_marks(w.text) for line in lines for w in line.words):
        for line in lines:
            for w in line.words:
                w.text = "".join(ch for ch in unicodedata.normalize("NFKC", w.text) if unicodedata.category(ch) != "Mn")
            line.words = [w for w in line.words if w.text.strip()]


def _is_marks(text: str) -> bool:
    return all(unicodedata.category(ch) in ("Mn", "Zs", "Lm") for ch in unicodedata.normalize("NFKC", text))


def _pdf_plain(pdf: Path) -> List[str]:
    try:
        raw = subprocess.run(["pdftotext", "-enc", "UTF-8", str(pdf), "-"], capture_output=True, timeout=120).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [tidy(re.sub(r"\s+", " ", p)) for p in raw.decode("utf-8", "replace").split("\f")[:-1]]


def _download(url: str, fh: Any) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "al-maktaba-catalog/1.0"})
    size = 0
    with urllib.request.urlopen(request, timeout=30) as resp:
        while chunk := resp.read(262144):
            size += len(chunk)
            if size > MAX_XML_BYTES:
                raise ValueError("archive XML too large")
            fh.write(chunk)


def archive_page_texts(url: str) -> List[str]:
    """Plain text of every page in an archive.org ``_djvu.xml`` file."""
    with tempfile.TemporaryFile() as fh:
        _download(url, fh)
        fh.seek(0)
        return [blocks_text(blocks_from_lines(lines, w, h)) for _, w, h, lines in _djvu_pages(fh)]


def _djvu_pages(fh: Any) -> Iterator[Tuple[int, float, float, List[Line]]]:
    number = 0
    for _, el in ET.iterparse(fh):
        if el.tag != "OBJECT":
            continue
        number += 1
        lines = []
        for node in el.iter("LINE"):
            words, ys = [], []
            for w in node.iter("WORD"):
                coords = [float(v) for v in (w.get("coords") or "").split(",")[:4] if v]
                if len(coords) == 4 and (w.text or "").strip():
                    words.append(Word(min(coords[0], coords[2]), max(coords[0], coords[2]), w.text.strip()))
                    ys += [coords[1], coords[3]]
            if words:
                lines.append(Line(min(w.x0 for w in words), min(ys), max(w.x1 for w in words), max(ys), words))
        yield number, float(el.get("width") or 1), float(el.get("height") or 1), lines
        el.clear()


SNIPPET_WORDS = 24


def snippet(text: str, terms: List[str], whole_words: bool = False) -> str:
    """The stretch of text with the most search words in it, marking them with ⟦ ⟧."""
    words = text.split()
    hits: List[Tuple[int, set]] = []
    for i, word in enumerate(words):
        found = set(terms).intersection(folded_words(word)) if whole_words else {t for t in terms if t in fold(word)}
        if found:
            hits.append((i, found))
    first = last = 0
    most = 0
    for n, (i, _) in enumerate(hits):
        near = [(j, found) for j, found in hits[n:n + SNIPPET_WORDS] if j < i + SNIPPET_WORDS]
        count = len(set().union(*(found for _, found in near)))
        if count > most:
            most, first, last = count, i, near[-1][0]
    start = max(0, min(first - (SNIPPET_WORDS - (last - first)) // 2, len(words) - SNIPPET_WORDS))
    end = start + SNIPPET_WORDS
    marked = {i for i, _ in hits}
    shown = " ".join(f"⟦{w}⟧" if i in marked else w for i, w in enumerate(words[start:end], start))
    return ("… " if start else "") + shown + (" …" if end < len(words) else "")
