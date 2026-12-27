"""Institute for Ihya of Indian Ulama Heritage (ihya.in): digital catalog of
Indian Islamic manuscripts (1st-14th AH) with bilingual metadata.

The portal exposes its whole manuscript table as a hashed JSON file declared in
the home page (``window.__IHYA_DATA__``: ``"ms":"/data/manuscripts.<hash>.json"``).
Records are metadata-only: the site's PDF button is a preview/order simulation and
there are no downloadable PDFs, so every record links to its manuscript page.
"""
import json
import re

from .common import get

SITE = "https://ihya.in/"
LABEL = "دار إحياء تراث علماء الهند"

SUBJECT_FANN = {
    "Hadith & Prophetic Traditions": "hadith",
    "Hadith Sciences & Isnad": "usul_hadith",
    "Hanafi Jurisprudence (Fiqh)": "fiqh",
    "Jurisprudence, Inheritance & Law": "fiqh",
    "Shafi'i, Maliki & Hanbali Fiqh": "fiqh",
    "Shi'i & Zaidi Jurisprudence": "fiqh",
    "Principles of Jurisprudence (Usul al-Fiqh)": "usul_fiqh",
    "Quranic Exegesis (Tafsir)": "tafsir",
    "Quran, Qira'at & Tajwid": "quran",
    "Theology & Islamic Creed (Kalam)": "aqaid",
    "Sufism, Spirituality & Ethics": "tasawwuf",
    "Biographies, Rijal & Genealogy": "tarajim",
    "History, Chronicles & Travelogue": "tareekh",
    "Prophetic Biography (Sirah)": "seerah",
    "Prayers, Litanies & Devotions": "azkar",
    "Arabic Grammar & Morphology": "nahw",
    "Rhetoric & Prosody": "lugha",
    "Dictionaries & Lexicography": "lugha",
    "Literature, Poetry & Epistolary": "lugha",
    "Logic & Philosophy": "mantiq",
    "Medicine, Unani & Anatomy": "other",
    "Miscellanies, Encyclopedias & Collections": "other",
    "Astronomy, Timekeeping & Astrology": "other",
    "Occult Sciences, Geomancy & Dream Interpretation": "other",
    "Religions, Polemics & Dialectics": "other",
    "Mathematics, Geometry & Mechanics": "other",
    "Geography, Arts, Calligraphy & Practical Sciences": "other",
    "Chemistry, Natural Sciences & Zoology": "other",
}


def find_data_url(page):
    """The current hashed manuscripts JSON path from the portal's inline config."""
    match = re.search(r'"ms"\s*:\s*"(/data/manuscripts\.[^"]+\.json)"', page or "")
    if not match:
        match = re.search(r'/data/manuscripts\.[0-9a-f]+\.json', page or "")
    if not match:
        return ""
    path = match.group(1) if match.lastindex else match.group(0)
    return SITE.rstrip("/") + path


def map_language(name):
    text = (name or "").lower()
    if "urdu" in text:
        return "ur"
    if any(word in text for word in ("hindi", "telugu", "gurmukhi", "sanskrit", "gujarati")):
        return "hi"
    if text == "english":
        return "en"
    # Arabic, Persian, mixed Arabic/Persian, Turkish, Pashto -> Arabic-script catalogue
    return "ar"


def map_fann(subject):
    if subject in SUBJECT_FANN:
        return SUBJECT_FANN[subject]
    low = (subject or "").lower()
    if "hadith" in low:
        return "usul_hadith" if ("science" in low or "isnad" in low) else "hadith"
    if "tafsir" in low or "exegesis" in low:
        return "tafsir"
    if "quran" in low:
        return "quran"
    if "fiqh" in low or "jurisprudence" in low:
        return "fiqh"
    if "sufism" in low or "spirituality" in low:
        return "tasawwuf"
    if "creed" in low or "kalam" in low:
        return "aqaid"
    if "sirah" in low or "biography" in low and "prophet" in low:
        return "seerah"
    if "logic" in low or "philosophy" in low:
        return "mantiq"
    if "grammar" in low or "morphology" in low:
        return "nahw"
    if "dictionar" in low or "lexicograph" in low or "rhetoric" in low or "literature" in low:
        return "lugha"
    if "history" in low or "chronicle" in low:
        return "tareekh"
    if "biograph" in low or "genealog" in low or "rijal" in low:
        return "tarajim"
    if "prayer" in low or "litani" in low or "devotion" in low:
        return "azkar"
    return "other"


def _year(ms):
    text = str(ms.get("copy_date_en") or "")
    match = re.search(r"(\d{4})\s*CE", text)
    if match:
        return match.group(1)
    match = re.search(r"(?:^|\D)(\d{4})(?:\D|$)", text)
    return match.group(1) if match else ""


def parse(manuscripts):
    out = []
    for ms in manuscripts or []:
        if not isinstance(ms, dict):
            continue
        ms_id = str(ms.get("ms_id") or "").strip()
        if not ms_id:
            continue
        title_ar = str(ms.get("title_ar") or "").strip()
        title_en = str(ms.get("title_en") or "").strip()
        title = title_ar or title_en
        if not title:
            continue
        cover = str(ms.get("cover_img") or "").strip()
        if cover and not cover.startswith(("http://", "https://")):
            cover = SITE + cover.lstrip("/")
        page = f"{SITE}manuscripts/{ms_id}"
        out.append({
            "id": f"ihya:{ms_id}",
            "title": title,
            "alt_title": title_en if title_ar else str(ms.get("alt_title_ar") or "").strip(),
            "author": str(ms.get("author_ar") or ms.get("author_en") or "").strip(),
            "fann": map_fann(str(ms.get("subject_en") or ms.get("subject_ar") or "")),
            "genre": str(ms.get("subject_en") or ms.get("subject_ar") or ""),
            "description": str(ms.get("incipit_ar") or ms.get("explicit_ar") or "")[:600],
            "cover": cover,
            "page": page,
            "pdf": "",
            "reader": page,
            "lang": map_language(str(ms.get("language_en") or ms.get("language_ar") or "")),
            "year": _year(ms),
            "manuscript": True,
        })
    return out


def harvest():
    page = get(SITE)
    url = find_data_url(page)
    if not url:
        print("  ihya: manuscript data URL not found on home page")
        return []
    body = get(url, timeout=120)
    if not body:
        return []
    try:
        data = json.loads(body)
    except ValueError as exc:
        print(f"  ihya: manifest parse failed: {exc}")
        return []
    books = parse(data)
    print(f"  ihya: {len(books)} manuscripts")
    return books
