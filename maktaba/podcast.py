"""Daily reading selection, episode generation, and podcast RSS feeds."""

from __future__ import annotations

import datetime as _dt
import email.utils
import hashlib
import json
import os
import re
import sqlite3
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from maktaba import tts

DEFAULT_AUDIO_DIR = "/data/maktaba/audio"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_PAGE_PROBES = 12
_SCRIPT_TEXT_LIMIT = 4000

_SCRIPT_LINES = {
    "ur": {
        "intro": "السلام علیکم! المکتبہ لائبریری کی روزانہ کی قرأت میں خوش آمدید۔",
        "no_text": "آج کے لیے متن دستیاب نہیں ہے۔",
        "outro": "امید ہے یہ قرأت آپ کو پسند آئی۔ اللہ حافظ۔",
    },
    "ar": {
        "intro": "السلام عليكم! أهلاً بكم في القراءة اليومية من مكتبة المکتبة.",
        "no_text": "لا يوجد نص متاح لهذا اليوم.",
        "outro": "شكراً لاستماعكم، وإلى اللقاء.",
    },
    "en": {
        "intro": "Welcome to the Al-Maktaba Library daily reading.",
        "no_text": "No reading text is available for today.",
        "outro": "Thank you for listening. See you tomorrow.",
    },
    "hi": {
        "intro": "नमस्कार! अल-मकतबा लाइब्रेरी की दैनिक पठन में आपका स्वागत है।",
        "no_text": "आज के लिए कोई पाठ उपलब्ध नहीं है।",
        "outro": "सुनने के लिए धन्यवाद। फिर मिलेंगे।",
    },
}


def _resolve_date(date_str: Optional[str]) -> str:
    if date_str is None:
        return _dt.datetime.now(_dt.timezone.utc).date().isoformat()
    if not isinstance(date_str, str) or not _DATE_RE.match(date_str.strip()):
        raise ValueError("date must be in YYYY-MM-DD format")
    value = date_str.strip()
    try:
        _dt.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"invalid date: {date_str!r}") from exc
    return value


def _validate_lang(lang: str) -> str:
    code = (lang or "").strip().lower() if isinstance(lang, str) else ""
    if code not in tts.VOICE_CATALOG:
        raise ValueError(f"unsupported language: {lang!r}")
    return code


def _hash_int(seed: str) -> int:
    return int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest()[:8], "big")


def _normalize_book(book: Dict[str, Any], lang: str) -> Dict[str, str]:
    return {
        "lang": str(book.get("lang") or lang),
        "book_id": str(book.get("book_id") or ""),
        "title": str(book.get("title") or ""),
        "author": str(book.get("author") or ""),
        "fann": str(book.get("fann") or ""),
        "source": str(book.get("source") or ""),
    }


def _attribution(book: Optional[Dict[str, str]]) -> str:
    if not book:
        return "Al-Maktaba Library"
    title = book.get("title") or book.get("book_id") or "Al-Maktaba"
    author = book.get("author") or ""
    source = book.get("source") or ""
    parts = [title]
    if author:
        parts.append(author)
    text = " — ".join(parts)
    if source:
        text += f" ({source})"
    return text + " · Al-Maktaba Library"


def _library_books(library: Any, lang: str) -> List[Dict[str, Any]]:
    if library is None:
        return []
    try:
        try:
            books = library.list_books(lang=lang, limit=500)
        except TypeError:
            books = library.list_books(lang)
    except (sqlite3.Error, OSError, AttributeError, ValueError, TypeError):
        return []
    if not isinstance(books, list):
        return []
    candidates = [
        book
        for book in books
        if isinstance(book, dict)
        and int(book.get("page_count") or 0) >= 1
        and int(book.get("text_chars") or 0) > 0
        and (book.get("book_id") or "")
    ]
    # Sort so selection does not depend on DB row ordering.
    candidates.sort(key=lambda b: str(b.get("book_id") or ""))
    return candidates


def _catalog_books(catalog: Any, lang: str) -> List[Dict[str, Any]]:
    if catalog is None:
        return []
    try:
        try:
            result = catalog.search(lang=lang, limit=200)
        except TypeError:
            result = catalog.search(lang)
    except (sqlite3.Error, OSError, AttributeError):
        return []
    if isinstance(result, dict):
        books = result.get("books") or []
    elif isinstance(result, list):
        books = result
    else:
        books = []
    candidates = [b for b in books if isinstance(b, dict) and (b.get("book_id") or "")]
    candidates.sort(key=lambda b: str(b.get("book_id") or ""))
    return candidates


def daily_reading(catalog: Any, library: Any, date_str: Optional[str] = None, lang: str = "ur") -> Dict[str, Any]:
    """Deterministically pick a book page for a date/language.

    Prefers an ingested library book/page with text; falls back to a catalog
    record with empty text when no library text exists. No network access.
    """
    date = _resolve_date(date_str)
    code = _validate_lang(lang)

    books = _library_books(library, code)
    if books:
        digest = _hash_int(f"{date}|{code}|book")
        chosen = books[digest % len(books)]
        book_id = str(chosen.get("book_id") or "")
        page_count = max(1, int(chosen.get("page_count") or 1))
        start_page = (_hash_int(f"{date}|{code}|page") % page_count) + 1
        text = ""
        selected_page = start_page
        for offset in range(min(page_count, _PAGE_PROBES)):
            page_no = ((start_page - 1 + offset) % page_count) + 1
            try:
                page_obj = library.get_page(code, book_id, page_no)
            except (sqlite3.Error, OSError, AttributeError, ValueError, TypeError):
                page_obj = None
            page_text = ""
            if isinstance(page_obj, dict):
                page_text = str(page_obj.get("text") or "").strip()
            if page_text:
                selected_page = page_no
                text = page_text
                break
        book = _normalize_book(chosen, code)
        return {
            "date": date,
            "lang": code,
            "book": book,
            "page": int(selected_page),
            "text": text,
            "attribution": _attribution(book),
        }

    catalog_books = _catalog_books(catalog, code)
    if catalog_books:
        digest = _hash_int(f"{date}|{code}|book")
        chosen = catalog_books[digest % len(catalog_books)]
        book = _normalize_book(chosen, code)
        return {
            "date": date,
            "lang": code,
            "book": book,
            "page": 0,
            "text": "",
            "attribution": _attribution(book),
        }

    return {
        "date": date,
        "lang": code,
        "book": None,
        "page": 0,
        "text": "",
        "attribution": "Al-Maktaba Library",
    }


def episode_path(
    lang: str,
    gender: str,
    date_str: Optional[str] = None,
    base_dir: str = DEFAULT_AUDIO_DIR,
) -> Path:
    code = _validate_lang(lang)
    normalized_gender = tts.normalize_gender(gender)
    date = _resolve_date(date_str)
    return Path(base_dir).expanduser() / "daily" / code / normalized_gender / f"{date}.mp3"


def _join_url(base_url: str, path: str) -> str:
    prefix = (base_url or "").strip().rstrip("/")
    return f"{prefix}{path}" if prefix else path


def _audio_url(lang: str, gender: str, date: str, base_url: str = "") -> str:
    return _join_url(base_url, f"/audio/daily/{lang}/{gender}/{date}.mp3")


def _feed_url(lang: str, gender: str, base_url: str = "") -> str:
    return _join_url(base_url, f"/feed/{lang}/{gender}.xml")


def _truncate_text(text: str, limit: int = _SCRIPT_TEXT_LIMIT) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    cut = cleaned[:limit]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip() + " …"


def _localized_lines(lang: str) -> Dict[str, str]:
    return _SCRIPT_LINES.get(lang, _SCRIPT_LINES["en"])


def _write_json_atomic(path: Path, payload: Dict[str, Any]) -> None:
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def generate_daily_episode(
    catalog: Any,
    library: Any,
    lang: str,
    gender: str,
    base_dir: str = DEFAULT_AUDIO_DIR,
    date_str: Optional[str] = None,
    base_url: str = "",
) -> Dict[str, Any]:
    """Generate the daily reading MP3 plus a sibling metadata JSON file."""
    code = _validate_lang(lang)
    normalized_gender = tts.normalize_gender(gender)
    date = _resolve_date(date_str)
    voice_info = tts.resolve_voice(code, normalized_gender)
    reading = daily_reading(catalog, library, date_str=date, lang=code)

    book = reading.get("book") or {}
    title = str(book.get("title") or "Al-Maktaba Daily Reading")
    author = str(book.get("author") or "")
    lines = _localized_lines(code)
    heading = f"{title} — {author}" if author else title
    body = _truncate_text(str(reading.get("text") or "")) or lines["no_text"]
    script = "\n\n".join([lines["intro"], heading, body, lines["outro"]])

    mp3_path = episode_path(code, normalized_gender, date, base_dir)
    mp3_path.parent.mkdir(parents=True, exist_ok=True)
    result = tts.synthesize(script, code, normalized_gender, str(mp3_path))

    audio_url = _audio_url(code, normalized_gender, date, base_url)
    feed_url = _feed_url(code, normalized_gender, base_url)
    metadata: Dict[str, Any] = {
        "date": date,
        "lang": code,
        "gender": normalized_gender,
        "voice": voice_info["voice"],
        "title": title,
        "book_id": str(book.get("book_id") or ""),
        "page": int(reading.get("page") or 0),
        "audio_file": str(mp3_path),
        "audio_url": audio_url,
        "feed_url": feed_url,
        "chars": int(result.get("chars") or len(script)),
    }
    if "duration" in result and result["duration"] is not None:
        metadata["duration"] = result["duration"]

    meta_path = mp3_path.with_suffix(".json")
    _write_json_atomic(meta_path, metadata)
    return metadata


def list_episodes(lang: str, gender: str, base_dir: str = DEFAULT_AUDIO_DIR) -> List[Dict[str, Any]]:
    """List generated episodes from metadata JSON files, newest first."""
    code = _validate_lang(lang)
    normalized_gender = tts.normalize_gender(gender)
    directory = Path(base_dir).expanduser() / "daily" / code / normalized_gender
    if not directory.is_dir():
        return []
    episodes: List[Dict[str, Any]] = []
    for path in directory.glob("*.json"):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(raw, dict):
            continue
        date = str(raw.get("date") or path.stem)
        episode = dict(raw)
        episode["date"] = date
        episode.setdefault("lang", code)
        episode.setdefault("gender", normalized_gender)
        if not episode.get("voice"):
            try:
                episode["voice"] = tts.resolve_voice(code, normalized_gender)["voice"]
            except ValueError:
                episode["voice"] = ""
        if not episode.get("audio_url"):
            episode["audio_url"] = _audio_url(code, normalized_gender, date)
        if not episode.get("feed_url"):
            episode["feed_url"] = _feed_url(code, normalized_gender)
        if not episode.get("audio_file"):
            episode["audio_file"] = str(episode_path(code, normalized_gender, date, base_dir))
        episode.setdefault("title", f"Daily Reading — {date}")
        episode.setdefault("book_id", "")
        episode.setdefault("page", 0)
        episodes.append(episode)
    episodes.sort(key=lambda item: (str(item.get("date") or ""), str(item.get("audio_url") or "")), reverse=True)
    return episodes


def _rss_text(value: Any) -> str:
    return "" if value is None else str(value)


def render_rss(
    lang: str,
    gender: str,
    base_dir: str = DEFAULT_AUDIO_DIR,
    base_url: str = "",
    title: Optional[str] = None,
) -> str:
    """Render an RSS 2.0 podcast feed for a language/gender pair."""
    code = _validate_lang(lang)
    normalized_gender = tts.normalize_gender(gender)
    episodes = list_episodes(code, normalized_gender, base_dir)
    episodes.sort(key=lambda item: (str(item.get("date") or ""), str(item.get("audio_url") or "")), reverse=True)

    channel_title = title or f"Al-Maktaba Daily Reading ({code.upper()} — {normalized_gender.title()})"
    link = _join_url(base_url, f"/feed/{code}/{normalized_gender}.xml")

    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = channel_title
    ET.SubElement(channel, "link").text = link
    ET.SubElement(channel, "description").text = (
        f"Daily reading from the Al-Maktaba Library in {code} ({normalized_gender} voice)."
    )
    ET.SubElement(channel, "language").text = code
    ET.SubElement(channel, "generator").text = "Al-Maktaba podcast"

    for episode in episodes:
        date = str(episode.get("date") or "")
        mp3_path = episode_path(code, normalized_gender, date, base_dir)
        try:
            length = mp3_path.stat().st_size
        except OSError:
            length = 0
        audio_url = _join_url(base_url, f"/audio/daily/{code}/{normalized_gender}/{date}.mp3")
        ep_title = _rss_text(episode.get("title")) or f"Daily Reading — {date}"

        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = ep_title
        ET.SubElement(item, "link").text = audio_url
        guid = ET.SubElement(item, "guid", {"isPermaLink": "true"})
        guid.text = audio_url
        try:
            day = _dt.date.fromisoformat(date)
            pub_date = email.utils.format_datetime(
                _dt.datetime(day.year, day.month, day.day, tzinfo=_dt.timezone.utc), usegmt=True
            )
        except ValueError:
            pub_date = ""
        if pub_date:
            ET.SubElement(item, "pubDate").text = pub_date
        description = ep_title
        page = episode.get("page")
        if page:
            description += f" (page {page})"
        ET.SubElement(item, "description").text = description
        ET.SubElement(
            item,
            "enclosure",
            {
                "url": audio_url,
                "length": str(length),
                "type": "audio/mpeg",
            },
        )

    if hasattr(ET, "indent"):
        ET.indent(rss, space="  ")
    xml_body = ET.tostring(rss, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + xml_body + "\n"
