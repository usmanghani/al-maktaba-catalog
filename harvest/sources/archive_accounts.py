"""Every upload of chosen archive.org accounts (data/archive-accounts.csv), e.g. @idara_ahl_e_sunnat.
The items join the archive.org list of their language as ordinary archive.org books, so the
reader, file list and search inside the book work as for any other archive.org book."""
import csv
import json
import os
import re
import urllib.parse

from .common import get

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
URDU = re.compile(r"[ٹڈڑںےۓہھگچپژ]")
ARABIC = re.compile(r"[\u0600-\u06FF]")
DEVANAGARI = re.compile(r"[\u0900-\u097F]")
API = "https://archive.org/services/search/beta/page_production/?"


def load_accounts():
    path = os.path.join(ROOT, "data", "archive-accounts.csv")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if (r.get("account") or "").strip()]


def language_of(fields):
    """The book's own script decides first (uploaders often tag Urdu books as Arabic)."""
    title = str(fields.get("title") or "")
    subjects = fields.get("subject") or []
    subjects = " ".join(map(str, subjects if isinstance(subjects, list) else [subjects]))
    langs = " ".join(map(str, fields.get("language") or [])).lower()
    if URDU.search(title):
        return "ur"
    if ARABIC.search(title):  # no Urdu-only letter in the title: the uploader's tag, then the subjects
        if re.search(r"\b(urd|urdu)\b", langs):
            return "ur"
        if re.search(r"\b(ara|arabic)\b", langs):
            return "ar"
        return "ur" if URDU.search(subjects) else "ar"
    if DEVANAGARI.search(title):
        return "hi"
    if re.search(r"\b(urd|urdu)\b", langs):
        return "ur"
    if re.search(r"\b(ara|arabic)\b", langs):
        return "ar"
    if re.search(r"\b(hin|hindi)\b", langs):
        return "hi"
    if re.search(r"\b(eng|english)\b", langs):
        return "en"
    return None


def uploads(account):
    acct = account if account.startswith("@") else "@" + account
    out, page = [], 1
    while True:
        raw = get(API + urllib.parse.urlencode({"user_query": "", "page_type": "account_details",
                                                 "page_target": acct, "hits_per_page": 100, "page": page}),
                  tries=4, timeout=90)
        try:
            hits = json.loads(raw)["response"]["body"]["page_elements"]["uploads"]["hits"]
        except (ValueError, KeyError, TypeError):
            print(f"  archive account {acct}: page {page} could not be read")
            break
        batch = [h.get("fields") or {} for h in hits.get("hits", [])]
        out += [f for f in batch if f.get("identifier") and f.get("mediatype") == "texts"]
        if not batch or page * 100 >= int(hits.get("total") or 0) or page >= 100:
            break
        page += 1
    return out


def harvest():
    """{lang: [(scrape-style item, maslak)]} for all listed accounts."""
    by_lang = {}
    for row in load_accounts():
        items = uploads(row["account"].strip())
        counts = {}
        for f in items:
            lang = language_of(f)
            if not lang:
                continue
            by_lang.setdefault(lang, []).append((f, (row.get("maslak") or "").strip()))
            counts[lang] = counts.get(lang, 0) + 1
        print(f"  archive account {row['account'].strip()}: {len(items)} texts {counts}")
    return by_lang
