"""Text cleaning and language-script quality checks for display, reading and audio.

Extracted PDF text is often noisy: page numbers, running headers, hard-wrapped
lines, legacy-font mojibake, and repeated fragments.  This module keeps the
reader and the audiobook generator from presenting or speaking that noise.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Iterable, List, Tuple

_ARABIC_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\u08A0-\u08FF\uFB50-\uFDFF\uFE70-\uFEFF]")
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_BIDI_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_PAGE_NUMBER_RE = re.compile(
    r"^\s*(?:page|p\.?|صفحہ|صفحه|صفحة|पृष्ठ)?\s*[0-9\u0660-\u0669\u06F0-\u06F9\u0966-\u096F]{1,5}\s*$",
    re.I,
)
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.I)
_SENTENCE_END = ".!?:;۔؟।…"
_CLOSING = "\"'”’»)]}"


def _letters(text: str) -> str:
    return "".join(ch for ch in text if ch.isalpha())


def _script_ratio(text: str, lang: str) -> float:
    letters = _letters(text)
    if not letters:
        return 0.0
    if lang in ("ur", "ar"):
        hits = sum(1 for ch in letters if _ARABIC_RE.match(ch))
    elif lang == "hi":
        hits = sum(1 for ch in letters if _DEVANAGARI_RE.match(ch))
    elif lang == "en":
        hits = sum(
            1
            for ch in letters
            if ch.isascii() or "LATIN" in unicodedata.name(ch, "")
        )
    else:
        return 1.0
    return hits / len(letters)


def text_quality(text: str, lang: str) -> Tuple[bool, str]:
    """Return (ok, reason) for whether extracted text is in the target script.

    This rejects legacy-font mojibake such as Latin gibberish for an Arabic/Urdu
    book, as well as Devanagari-less Hindi pages and line-per-word extracts.
    """
    value = (text or "").strip()
    if not value:
        return False, "no_text"
    compact = re.sub(r"\s+", "", value)
    if len(compact) < 4:
        return False, "sparse_text:short"
    ratio = _script_ratio(value, lang)
    if lang in ("ur", "ar") and ratio < 0.45:
        return False, f"non_arabic_text:{ratio:.2f}"
    if lang == "hi" and ratio < 0.4:
        return False, f"non_devanagari_text:{ratio:.2f}"
    if lang == "en" and ratio < 0.55:
        return False, f"non_latin_text:{ratio:.2f}"
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in value.splitlines() if ln.strip()]
    if len(lines) >= 6:
        short = sum(1 for ln in lines if len(re.sub(r"[^A-Za-z\u0600-\u06FF\u0900-\u097F]", "", ln)) <= 2)
        if short / len(lines) > 0.55:
            return False, f"line_fragments:{short}/{len(lines)}"
    if len(lines) >= 20:
        unique = len(set(lines)) / len(lines)
        if unique < 0.12:
            return False, f"repetitive_text:{len(set(lines))}/{len(lines)}"
    return True, ""


def _clean_line(line: str) -> str:
    line = unicodedata.normalize("NFC", line)
    line = line.replace("\u00a0", " ").replace("\u2009", " ").replace("\u202f", " ")
    line = "".join(ch for ch in line if ord(ch) >= 32 or ch == "\t")
    line = re.sub(r"[ \t]+", " ", line).strip()
    return line


def clean_page_text(text: str, lang: str = "", *, for_speech: bool = False) -> str:
    """Normalize one page of extracted text into readable paragraphs.

    Removes bidi controls, page-number lines, URLs and noise; joins hard-wrapped
    PDF lines into paragraphs; collapses duplicate fragments.  No page markers
    remain, so display and narration flow continuously.
    """
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n\n")
    raw = _BIDI_RE.sub("", raw)
    raw = "".join(ch for ch in raw if ch in "\n\t" or ord(ch) >= 32)
    # Join lines ending with a hyphen to the next line before splitting.
    raw = re.sub(r"([A-Za-z])-\n([a-z])", r"\1\2", raw)

    blocks: List[str] = []
    current: List[str] = []
    for raw_line in raw.split("\n"):
        line = _clean_line(raw_line)
        if not line:
            if current:
                blocks.append(" ".join(current))
                current = []
            continue
        if _PAGE_NUMBER_RE.match(line):
            continue
        if _URL_RE.fullmatch(line):
            continue
        line = _URL_RE.sub("", line).strip()
        if not line:
            continue
        # Lines made solely of punctuation / symbols are extraction noise.
        if not any(ch.isalnum() for ch in line):
            continue
        current.append(line)
    if current:
        blocks.append(" ".join(current))

    if for_speech:
        blocks = [re.sub(r"\[\d+\]", "", b).strip() for b in blocks]
        blocks = [b for b in blocks if b]
    result: List[str] = []
    seen_recent = []
    for block in blocks:
        block = re.sub(r"\s+", " ", block).strip()
        if not block:
            continue
        # Drop exact consecutive duplicates (running headers, repeated lines).
        if result and block == result[-1]:
            continue
        base = [ch for ch in block if not ch.isspace() and not unicodedata.category(ch).startswith("M")]
        letters = sum(1 for ch in base if ch.isalpha())
        if len(base) < 4 or (len(base) <= 80 and letters / max(1, len(base)) < 0.55):
            continue
        if len(base) <= 16 and not any(ch.isalpha() for ch in block):
            continue
        result.append(block)
    return "\n\n".join(result).strip()


def clean_for_speech(text: str, lang: str = "") -> str:
    cleaned = clean_page_text(text, lang, for_speech=True)
    return re.sub(r"\n{3,}", "\n\n", cleaned)


def combine_pages(pages: Iterable[str], lang: str = "") -> str:
    """Join cleaned pages into continuous prose, removing repeated headers."""
    cleaned_pages: List[List[str]] = []
    for page in pages:
        cleaned = clean_page_text(page, lang)
        paras = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
        if paras:
            cleaned_pages.append(paras)
    if not cleaned_pages:
        return ""
    counts: Counter = Counter()
    for paras in cleaned_pages:
        for p in set(paras):
            counts[p] += 1
    repeated_short = {
        p for p, n in counts.items()
        if len(cleaned_pages) >= 2 and n >= 2 and len(p) < 120 and not p.endswith(tuple(_SENTENCE_END))
    }
    out: List[str] = []
    seen = set()
    for paras in cleaned_pages:
        for para in paras:
            if para in repeated_short:
                continue
            if out and para == out[-1]:
                continue
            # Avoid identical sentence block repeated across pages.
            if len(para) > 40 and para in seen:
                continue
            seen.add(para)
            out.append(para)
    return "\n\n".join(out).strip()


_COMMON_WORDS = {
    "ur": {
        "کے", "کی", "کا", "میں", "سے", "کو", "نے", "یہ", "وہ", "پر", "کہ", "بھی", "نہیں",
        "ہے", "ہیں", "تھا", "تھی", "تھے", "اور", "یا", "لیکن", "اگر", "تو", "کر", "کیا",
        "گیا", "گئے", "ہوا", "ہوئے", "لیے", "ساتھ", "بعد", "پہلے", "ایک", "دو", "اس", "ان",
        "جن", "کچھ", "سب", "اللہ", "رسول", "حدیث", "کتاب", "باب", "فصل", "مسلم", "بخاری",
        "ہر", "کوئی", "اپنے", "اپنی", "انہوں", "انہیں", "جس", "جب", "تب", "پھر", "اسی",
    },
    "ar": {
        "في", "من", "على", "إلى", "عن", "أن", "إن", "هذا", "هذه", "الذي", "التي", "كان",
        "كانت", "قال", "قالت", "الله", "رسول", "بن", "ابن", "باب", "فصل", "كتاب", "حديث",
        "صحيح", "مسلم", "بخاري", "وقد", "كما", "لا", "ما", "هو", "هي", "هم", "أنا", "نحن",
        "لك", "له", "بها", "به", "ثم", "أو", "أم", "بل", "حتى", "إذا", "كل", "بعض", "غير",
        "بين", "عند", "لدى", "علي", "الي", "فيها", "منه", "عنه", "ذلك", "تلك", "واحد",
    },
    "en": {
        "the", "and", "of", "to", "in", "is", "that", "for", "with", "as", "was", "on", "by",
        "this", "it", "be", "are", "from", "at", "or", "an", "but", "not", "have", "had",
        "his", "her", "their", "they", "we", "you", "he", "she", "which", "who", "will",
        "would", "can", "could", "all", "also", "has", "been", "were", "there", "when",
        "then", "than", "into", "more", "one", "some", "first", "page", "text", "says",
    },
    "hi": {
        "के", "की", "का", "है", "हैं", "और", "से", "को", "में", "यह", "वह", "पर", "एक",
        "कि", "भी", "नहीं", "था", "थी", "थे", "हो", "कर", "किया", "गया", "गई", "लिए",
        "साथ", "बाद", "पहले", "दो", "इस", "उस", "जो", "तो", "कुछ", "सब", "अल्लाह",
        "हुए", "रहा", "रही", "रहे", "अपने", "अपनी", "जिस", "जब", "तब", "फिर", "क्योंकि",
    },
}

_NORMAL_PUNCT = set(" .,;:!?؟۔،؛।()[]{}«»\"'“”‘’—–-…*•\n\t")


def _tokenize(text: str) -> List[str]:
    # Python's \w omits combining marks, which would split Urdu/Arabic/Hindi words.
    tokens: List[str] = []
    current: List[str] = []
    for ch in text:
        category = unicodedata.category(ch)
        if ch.isalpha() or category in ("Mn", "Mc", "Me"):
            current.append(ch)
        else:
            if current:
                tokens.append("".join(current))
                current = []
    if current:
        tokens.append("".join(current))
    return tokens


def _normalize_token(token: str, lang: str) -> str:
    value = unicodedata.normalize("NFKC", token).lower()
    if lang in ("ur", "ar"):
        value = re.sub(r"[\u064B-\u065F\u0670\u06D6-\u06ED]", "", value)
        value = value.replace("ي", "ی") if lang == "ur" else value.replace("ى", "ي").replace("ی", "ي")
        value = value.replace("ك", "ک") if lang == "ur" else value.replace("ک", "ك")
    return value


_URDU_VARIANT = set("پچژگکیٹڈڑںےہۂۓ")
_ARABIC_VARIANT = set("يكةىئؤإأآ")


def _variant_ok(text: str, lang: str) -> Tuple[bool, str]:
    if lang == "ur":
        urdu = sum(1 for ch in text if ch in _URDU_VARIANT)
        arabic = sum(1 for ch in text if ch in _ARABIC_VARIANT)
        if urdu == 0 and arabic >= 3:
            return False, f"urdu_script_mismatch:{urdu}/{arabic}"
    elif lang == "ar":
        urdu = sum(1 for ch in text if ch in _URDU_VARIANT)
        arabic = sum(1 for ch in text if ch in _ARABIC_VARIANT)
        if urdu >= 3 and urdu > arabic:
            return False, f"arabic_script_mismatch:{urdu}/{arabic}"
    return True, ""


def word_quality(text: str, lang: str) -> Tuple[bool, str]:
    """Catch OCR gibberish that has the right script but not real words.

    Uses a small high-frequency function-word vocabulary per language; real
    prose almost always contains several of them, while broken legacy-font or
    bad-OCR output has very few.  Also rejects symbol-heavy noise.
    """
    value = (text or "").strip()
    if not value:
        return False, "no_text"
    tokens = [_normalize_token(t, lang) for t in _tokenize(value)]
    tokens = [t for t in tokens if t]
    if not tokens:
        return False, "no_words"
    common = {_normalize_token(w, lang) for w in _COMMON_WORDS.get(lang, set())}
    hits = sum(1 for t in tokens if t in common)
    if len(tokens) >= 6:
        if len(tokens) >= 25:
            required = int(len(tokens) * 0.12 + 0.999)
        else:
            required = 1
        if hits < required:
            return False, f"low_common_words:{hits}/{len(tokens)}"
    elif len(tokens) >= 2 and hits < 1:
        return False, f"low_common_words:{hits}/{len(tokens)}"
    compact = re.sub(r"\s+", "", value)
    # Combining marks (Arabic/Urdu/Hindi diacritics) are letters, not noise.
    base = [ch for ch in compact if not unicodedata.category(ch).startswith("M")]
    if not base:
        return False, "no_words"
    noise = sum(1 for ch in base if not ch.isalnum() and ch not in _NORMAL_PUNCT)
    if len(base) >= 40 and noise / len(base) > 0.15:
        return False, f"noisy_symbols:{noise}/{len(base)}"
    digits = sum(1 for ch in base if ch.isdigit())
    if len(base) >= 60 and digits / len(base) > 0.12:
        return False, f"noisy_digits:{digits}/{len(base)}"
    punctuation = sum(1 for ch in base if not ch.isalnum() and ch in _NORMAL_PUNCT)
    if len(base) >= 80 and punctuation / len(base) > 0.18:
        return False, f"noisy_punctuation:{punctuation}/{len(base)}"
    return _variant_ok(value, lang)


def prose_quality(text: str, lang: str) -> Tuple[bool, str]:
    ok, reason = text_quality(text, lang)
    if not ok:
        return ok, reason
    return word_quality(text, lang)


def excerpt_quality_ok(text: str, lang: str, min_chars: int = 40) -> bool:
    ok, _ = prose_quality(text, lang)
    return ok and len(text.strip()) >= min_chars
