"""Harvests book records (links only, no files) into site/data/*.json for Al-Maktaba al-Basiqa.

Runs daily in GitHub Actions. Python standard library only.
Sources: archive.org scrape API (most-read books plus everything added in the last RECENT_DAYS days),
archive.org multi-book items, and the book websites listed in SITES.
"""
import csv
import gzip
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(__file__))
import telegram
from sections import is_darsi, is_manuscript, is_taaruf
from sources import alahazratnet, alahazratnetwork, alarifeen, archive_accounts, archive_items, blogger, dawateislami, gdrive, hanafimaktaba, ihya, islamtheworld, kitabosunnat, mawsua, rekhta, scribd
from classify import _VOL, FANN_LABELS, century_of, clean_title, detect_fann, is_generic, norm, volume_of, work_key  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "site", "data")
UA = "AlMaktabaAlBasiqa/1.0 (free Islamic library catalog; links only)"

MASLAK_LABELS = {
    "ahlesunnat": "اہلسنت و جماعت",
    "deobandi": "دیوبندی",
    "ahlehadith": "اہلحدیث / سلفی",
    "shia": "شیعہ",
    "qadiani": "قادیانی",
    "ghair_muslim": "غیر مسلم",
    "other": "دیگر بدمذہب",
    "none": "غیر متعین",
}

ISLAMIC_SUBJECTS = ("islam OR islamic OR muslim OR quran OR koran OR hadith OR hadees OR fiqh OR tafsir OR "
                    "tafseer OR fatawa OR fatwa OR seerat OR sirah OR tasawwuf OR sufism OR aqeedah OR hanafi")
ISLAMIC_WORDS = ("تفسیر OR تفسير OR حدیث OR حديث OR فقہ OR فقه OR فتاوی OR فتاوى OR قرآن OR القرآن OR سیرت OR سيرة OR "
                 "عقائد OR العقيدة OR تصوف OR نماز OR صلاة OR مسائل OR شرح OR رضویہ OR حنفی OR الحنفي")

HINDI_WORDS = ("इस्लाम OR इस्लामी OR क़ुरआन OR कुरआन OR कुरान OR हदीस OR नमाज OR नमाज़ OR मुस्लिम OR "
               "फ़िक़्ह OR तफ़सीर OR तफसीर OR सीरत OR फतावा OR फ़तावा")

# (language key, label, query, max records); every language here gets its own tab on the site

QUERIES = [
    ("ur", "اردو",
     f"mediatype:texts AND language:(urd OR urdu OR Urdu) AND (subject:({ISLAMIC_SUBJECTS}) OR title:({ISLAMIC_WORDS}) OR subject:({ISLAMIC_WORDS}))",
     int(os.environ.get("MAX_UR", "25000"))),
    ("ar", "عربی",
     f"mediatype:texts AND language:(ara OR arabic OR Arabic) AND (subject:({ISLAMIC_SUBJECTS}) OR title:({ISLAMIC_WORDS}) OR subject:({ISLAMIC_WORDS}))",
     int(os.environ.get("MAX_AR", "30000"))),
    # English: books archive.org tags with an Islamic subject (titles alone would bring in too much else)
    ("en", "English",
     f"mediatype:texts AND language:(eng OR english OR English) AND subject:({ISLAMIC_SUBJECTS})",
     int(os.environ.get("MAX_EN", "15000"))),
    ("hi", "हिन्दी",
     f"mediatype:texts AND language:(hin OR hindi OR Hindi) AND (subject:({ISLAMIC_SUBJECTS}) OR title:({HINDI_WORDS}) OR subject:({HINDI_WORDS}))",
     int(os.environ.get("MAX_HI", "10000"))),
]
FIELDS = "identifier,title,creator,date,subject,downloads,language"
# English and Hindi uploads tagged "islam" include attacks on Islam, Hindu scriptures and other religions'
# books; they are left out of those two lists
OFF_TOPIC = re.compile(
    r"\b(sex|sexual|ali sina|rangeela|rangila|hindutva|savarkar|veda|vedas|rigveda|atharvaveda|yajurveda|samaveda|"
    r"manusmriti|manu smriti|arya ?samaj|aryamantavya|bible|jesus|christ|christian|christianity|catholic|vatican|gospel|"
    r"apostate|ex-?muslim|islamophobia|jihad watch|answering islam|faith freedom)\b"
    r"|रंगीला|नँगी|नंगी|बलात्कार|हिंदुत्व|हिन्दुत्व|ऋग्वेद|अथर्ववेद|यजुर्वेद|सामवेद|वेदों|आर्य समाज|मनुस्मृति|सेक्स", re.I)
# English / Hindi uploads that name a Salafi publisher or translator: their notes carry that maslak
SALAFI = re.compile(r"\b(salafi|salafiyyah|darussalam|dar-us-salam|dawood raaz|daud raaz|ahle? ?hadith|ahl al-hadith|zubair ali zai)\b", re.I)
URDU_ONLY_LETTERS = re.compile(r"[ٹڈڑںےۓھگچپژکیۃ]")  # Urdu / Persian letters, not used in Arabic
# new uploads have few downloads, so they are fetched separately and kept even outside the top list
RECENT_DAYS = int(os.environ.get("RECENT_DAYS", "120"))
MAX_RECENT = int(os.environ.get("MAX_RECENT", "8000"))


def get_json(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.load(r)
        except Exception as e:  # network hiccup: wait and retry
            print("  retry", i + 1, e, file=sys.stderr)
            time.sleep(5 * (i + 1))
    raise RuntimeError("failed: " + url)


def scrape(query, limit, sort="downloads desc"):
    """archive.org scrape API with cursor paging, most-downloaded first."""
    items, cursor = [], None
    while len(items) < limit:
        params = {"q": query, "fields": FIELDS, "count": "10000", "sorts": sort}
        if cursor:
            params["cursor"] = cursor
        # spaces must be %20, not "+": archive.org misreads "+" in this API
        data = get_json("https://archive.org/services/search/v1/scrape?"
                        + urllib.parse.urlencode(params, quote_via=urllib.parse.quote))
        batch = data.get("items", [])
        items.extend(batch)
        print(f"  {len(items)} / {data.get('total')}")
        cursor = data.get("cursor")
        if not cursor or not batch:
            break
        time.sleep(1)
    return items[:limit]


def first(v):
    if isinstance(v, list):
        return str(v[0]) if v else ""
    return str(v or "")


def load_authors():
    authors = []
    with open(os.path.join(ROOT, "data", "authors.csv"), encoding="utf-8") as f:
        for row in csv.DictReader(f):
            variants = [norm(v) for v in row["variants"].split("|") if v.strip()]
            works = [norm(v) for v in (row.get("works") or "").split("|") if v.strip()]
            authors.append({"variants": [v for v in variants if len(v) >= 4], "display": row["display"],
                            "works": [w for w in works if len(w) >= 4],
                            "maslak": row["maslak"].strip(), "death": row["death_hijri"].strip()})
    return authors


def load_titles():
    """Hand-checked Urdu names for books uploaded with Roman/English titles (data/titles-ur.csv)."""
    path = os.path.join(ROOT, "data", "titles-ur.csv")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return {r["identifier"].strip(): r["title_ur"].strip() for r in csv.DictReader(f) if r.get("title_ur", "").strip()}


def load_corrections():
    """Approved fixes from reports (data/corrections.csv); an empty cell leaves that field as harvested."""
    path = os.path.join(ROOT, "data", "corrections.csv")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return {r["identifier"].strip(): r for r in csv.DictReader(f) if r.get("identifier", "").strip()}


ARABIC_SCRIPT = re.compile(r"[\u0600-\u06FF]")


# words that mark a commentary (sharh / hashiya) or a translation in a title (after norm())
SHARH_MARKERS = ("شرح", "شروح", "شروحات", "حاشیہ", "حواشی", "تعلیقات", "sharh", "sharah", "sharha", "shareh",
                 "hashiya", "hashia", "commentary")
TARJUMA_MARKERS = ("ترجمہ", "مترجم", "tarjuma", "tarjama", "tarjamah", "tarjma", "translation", "translated", "mutarjam")
# well-known commentaries whose names don't contain the word "sharh"
KNOWN_SHURUH = tuple(norm(x) for x in (
    "اشرف الہدایہ", "احسن الہدایہ", "عین الہدایہ", "ashraf ul hidaya", "ahsan ul hidaya", "تفہیم البخاری",
    "tafheem ul bukhari", "نعمۃ الباری", "nemat ul bari", "نزہۃ القاری", "nuzhat ul qari", "nuzha tul qari",
    "فتح الباری", "عمدۃ القاری", "ارشاد الساری", "فیض الباری", "انعام الباری", "کشف الباری", "مرآۃ المناجیح",
    "اشعۃ اللمعات", "مرقاۃ المفاتیح", "تحفۃ الاحوذی", "عون المعبود", "بذل المجہود", "اوجز المسالک",
    "فتح الملہم", "عطائین"))
# fields where a translator's notes can carry his own maslak; other translations keep the original's
DOCTRINAL_FANN = {"hadith", "sharh_hadith", "usul_hadith", "fiqh", "usul_fiqh", "fatawa", "tafsir", "quran", "aqaid"}
CLASSICAL_BEFORE = 1000  # hijri: a scholar who died before this did not write a modern Urdu commentary


def _word_pos(t, words):
    """Position of the first of `words` found as a whole word in the padded, normalised text t."""
    best = None
    for w in words:
        m = re.search(r"(?<=\s)" + re.escape(w) + r"(?=\s)", t)
        if m and (best is None or m.start() < best):
            best = m.start()
    return best


def derived_kind(text):
    """("sharh" | "tarjuma" | "", position of the marker) for a normalised, space-padded title."""
    pos = _word_pos(text, SHARH_MARKERS)
    known = min((text.find(k) for k in KNOWN_SHURUH if k in text), default=None)
    if known is not None and (pos is None or known < pos):
        return "sharh", known
    if pos is not None:
        return "sharh", pos
    pos = _word_pos(text, TARJUMA_MARKERS)
    return ("tarjuma", pos) if pos is not None else ("", None)


def _has_work(t, w):
    """A known work named as whole words in the padded title: "الکافی" (al-Kulayni) is not in "الکافیہ"."""
    return (" " + w + " ") in t


def _after_sharh(t, w):
    pos = _word_pos(t, SHARH_MARKERS)
    return pos is not None and t.find(" " + w + " ") > pos


def match_author(creator, title, authors):
    """1) author name in the creator field, 2) a known work in the title,
    3) a long author name inside the title (e.g. 'Kashf al-Mahjoob by Data Ganj Bakhsh')."""
    c, t = norm(creator), " " + norm(title) + " "
    if c:
        for a in authors:
            if any(v in c for v in a["variants"]):
                return a
    # a commentary (sharh) on a known work is by someone else, so don't credit the original author
    def credited(w):
        return _has_work(t, w) and not _after_sharh(t, w)
    for a in authors:
        if any(credited(w) for w in a["works"]):
            return a
    for a in authors:
        if any(len(v) >= 8 and v in t for v in a["variants"]):
            return a
    return None


def is_original_author(a, title):
    """True when `a` wrote the book that this title comments on (e.g. Imam Ibn Majah for
    "شرح سنن ابن ماجہ"), so the commentary's maslak must not be taken from `a`."""
    t = " " + norm(title) + " "
    kind, pos = derived_kind(t)
    if kind != "sharh":
        return False
    hits = [t.find(" " + w + " ") for w in a["works"] if _has_work(t, w)]
    if any(h <= pos for h in hits):
        return False  # a's own book is named first: "فتح الباری شرح صحیح بخاری" is Ibn Hajar's
    if hits:
        return True   # a's book is what is being explained: "شرح سنن ابن ماجہ"
    try:
        return int(a["death"]) < CLASSICAL_BEFORE
    except (TypeError, ValueError):
        return False


_NAMED_TRANSLATOR = re.compile(r"(translation|translated|tarjuma|tarjama|tarjamah|ترجمہ)\s+(by|از)\s+\S|مترجم\s+\S")


_CREATOR_SHARIH = re.compile(r"(^|\s)(شارح|شرح|حاشیہ|sharhe|sharih|shareh|sharah by|sharh by|commentary by)\s")


def attribute(creator, title, fann, authors, uploaders=()):
    """(author record or None, author name to show, maslak).

    The maslak always comes from a matched author, never from the uploader. For a commentary the
    commentator's maslak is used; for a translation of a hadith / fiqh / tafsir book that names its
    translator, the translator's. When that person is not known the maslak is left unidentified."""
    # The creator field itself may name the commentator: "..., شارح مفتی فیض احمد اویسی".
    m = _CREATOR_SHARIH.search(norm(creator))
    if m:
        tail = norm(creator)[m.end():]
        b = next((x for x in authors if any(v in tail for v in x["variants"])
                  and not any(w in tail for w in x["works"])), None)
        if b is not None and not is_original_author(b, title):
            return b, b["display"], b["maslak"]
    a = match_author(creator, title, authors)
    shown_creator = "" if is_uploader(creator, uploaders) else creator
    if a is None:
        return None, shown_creator, ""
    t = " " + norm(title) + " "
    if is_original_author(a, title):
        pool = [x for x in authors if x is not a]
        c = "" if any(v in norm(creator) for v in a["variants"]) else creator
        for _ in range(3):
            b = match_author(c, title, pool)
            if b is None or not is_original_author(b, title):
                break
            pool.remove(b)
        else:
            b = None
        if b is not None:
            return b, b["display"], b["maslak"]
        return None, ("" if is_uploader(c, uploaders) else c), ""
    kind, pos = derived_kind(t)
    if kind == "tarjuma" and fann in DOCTRINAL_FANN:
        text = norm(creator) + " " + t
        m = _NAMED_TRANSLATOR.search(text)
        if m:
            tail = text[m.start():]
            b = next((x for x in authors if x is not a and any(v in tail for v in x["variants"])), None)
            return a, a["display"], (b["maslak"] if b else "")
    return a, a["display"], a["maslak"]


def load_uploaders():
    """Names of uploaders, libraries and channels (data/uploaders.csv) that archive.org shows as the
    'creator' of a book. They are not authors, so the book shows no author instead of theirs."""
    path = os.path.join(ROOT, "data", "uploaders.csv")
    if not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8") as f:
        return {norm(r["name"]) for r in csv.DictReader(f) if r.get("name", "").strip()}


_UPLOADER_HINTS = re.compile(r"https?|www|\.com|\.org|\.net|\.pk|blogspot|wordpress|gmail|@|library|libary|"
                             r"لائبریری|media|uploaded by|upload|ketabpedia|telegram|ٹیلیگرام|channel|چینل|"
                             r"\bcentre\b|\bcenter\b|services|سروسز|collection|miscellaneous", re.I)


def is_uploader(creator, uploaders=()):
    c = str(creator or "").strip()
    return bool(c) and (norm(c) in uploaders or bool(_UPLOADER_HINTS.search(c)))


def main():
    os.makedirs(OUT, exist_ok=True)
    authors = load_authors()
    uploaders = load_uploaders()
    titles_ur = load_titles()
    corrections = load_corrections()
    meta = {"updated": time.strftime("%Y-%m-%d"), "languages": {}, "fann": FANN_LABELS, "maslak": MASLAK_LABELS}
    meta["authors"] = {a["display"]: {"maslak": a["maslak"], "death": a["death"]} for a in authors}
    # Telegram is off: its public previews list few real books and files cannot be read on the site
    tg_books = telegram.harvest() if os.environ.get("USE_TELEGRAM") == "1" else []
    # other book sites: (key, module, label shown on the site, maslak of the publisher or "")
    SITES = [
        ("dawateislami", dawateislami, "دعوت اسلامی", "ahlesunnat"),
        ("alahazratnetwork", alahazratnetwork, "اعلیٰ حضرت نیٹ ورک", "ahlesunnat"),
        ("hanafimaktaba", hanafimaktaba, "المكتبة الفقهية الحنفية", ""),
        ("mawsua", mawsua, "موسوعة الحنفية", ""),
        ("alahazratnet", alahazratnet, "alahazrat.net", "ahlesunnat"),
        # Sultan Bahoo's books and the Sarwari Qadri order's own; the order's later authors are not in
        # data/authors.csv, so their maslak stays unidentified
        ("alarifeen", alarifeen, "العارفین (alarifeen.org)", ""),
        ("ataunnabi", blogger.Site("https://www.ataunnabi.com", "ataunnabi"), "عطاء النبی", "ahlesunnat"),
        ("aswajabooks", blogger.Site("https://www.aswajabooks.com", "aswajabooks"), "مكتبة أهل السنة والجماعة", ""),
        # an Ahl-e-Hadith library: books by authors missing from data/authors.csv are labelled ahlehadith
        ("kitabosunnat", kitabosunnat, "کتاب و سنت (محدث لائبریری)", "ahlehadith"),
        ("archivefile", archive_items, "archive.org (مجموعے)", ""),
        # Rekhta's Islamiyat and Sufism books: read on Rekhta only (no PDF there), mixed maslaks
        ("rekhta", rekhta, "ریختہ (rekhta.org)", ""),
        # Ihya's manuscript catalog: metadata-only (no downloadable PDFs on the site)
        ("ihya", ihya, "دار إحياء تراث علماء الهند", ""),
        # Scribd documents listed by hand in data/scribd.csv (Scribd allows no automatic reading)
        ("scribd", scribd, "Scribd", ""),
        # public Google Drive folders of books, listed in data/gdrive-folders.csv
        ("gdrive", gdrive, "Google Drive (درسی کتب)", ""),
        # books of Peer Saien Ghulam Rasool Qasmi's platform; the site names no maslak, but its titles
        # (Milad, Dalail al-Khayrat, «اہل سنت کی پہچان») are Ahl-e-Sunnat
        ("islamtheworld", islamtheworld, "Islam the World Religion (islamtheworldreligion.com)", "ahlesunnat"),
    ]
    site_books = []
    for key, mod, site_label, site_maslak in SITES:
        if os.environ.get("SKIP_SITES") == "1":
            break
        print("Harvesting", key)
        try:
            for b in mod.harvest():
                b.update(source=key, site_label=site_label, site_maslak=b.pop("site_maslak_override", None) or site_maslak)
                site_books.append(b)
        except Exception as e:  # one broken site must not stop the weekly build
            print(f"  {key} failed: {e}")
    meta["sources"] = {"archive": "archive.org", "idara": "دار اہل السنہ (archive.org)", "telegram": "Telegram",
                       **{k: lbl for k, _, lbl, _ in SITES}}
    # every upload of chosen archive.org accounts (data/archive-accounts.csv) joins the archive.org list
    try:
        account_items = archive_accounts.harvest() if os.environ.get("SKIP_SITES") != "1" else {}
    except Exception as e:
        print("  archive accounts failed:", e)
        account_items = {}
    for lang, label, query, limit in QUERIES:
        print("Harvesting", label)
        darsi_ids, manuscript_ids = set(), set()
        raw = scrape(query, limit)
        since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - RECENT_DAYS * 86400))
        try:
            raw += scrape(f"({query}) AND addeddate:[{since} TO 2100-01-01]", MAX_RECENT, "addeddate desc")
        except RuntimeError as e:  # the top list alone still builds the site
            print("  recent uploads failed:", e)
        account_maslak = {}
        for f, acct_maslak in account_items.get(lang, []):
            raw.append(f)
            account_maslak[f["identifier"]] = acct_maslak
        records, seen = [], set()
        unmatched_creators = Counter()
        unmatched_samples = defaultdict(list)
        for it in raw:
            ident = it.get("identifier")
            if not ident or ident in seen:
                continue
            seen.add(ident)
            title = first(it.get("title")).strip()
            if not title:
                continue
            creator = first(it.get("creator")).strip()
            subjects = it.get("subject") or []
            subjects = subjects if isinstance(subjects, list) else [subjects]
            if lang in ("en", "hi") and OFF_TOPIC.search(" ".join([title, creator, ident, *map(str, subjects)])):
                continue
            if lang == "en" and URDU_ONLY_LETTERS.search(title):  # an Urdu book tagged English: it is in the Urdu list
                continue
            fann = detect_fann(title, " ".join(map(str, subjects)))
            if is_manuscript(" ".join(map(str, subjects))):
                manuscript_ids.add(ident)
            a, author_name, maslak = attribute(creator, title, fann, authors, uploaders)
            if lang in ("en", "hi") and creator and not is_uploader(creator, uploaders):
                author_name = creator  # English / Hindi lists show the author as their readers write the name
            if a is None and creator and author_name:
                unmatched_creators[creator] += 1
                if len(unmatched_samples[creator]) < 3:
                    unmatched_samples[creator].append([ident, title[:180]])
            if lang in ("en", "hi") and SALAFI.search(" ".join([title, creator])):
                maslak = "ahlehadith"
            if not maslak and account_maslak.get(ident):
                maslak = account_maslak[ident]  # the account's own maslak, when no author was matched
            display_source = clean_title(title)
            # Roman titles stay as written: letter-by-letter conversion produced wrong names
            display = display_source
            wk = work_key(display_source)
            records.append([
                ident,                                   # 0 archive.org identifier
                display[:200],                           # 1 cleaned display title
                author_name[:120],                       # 2 author (display name if known; "" for uploaders)
                fann,                                    # 3 fann key
                maslak,                                  # 4 maslak key (of the author, sharih or translator)
                century_of(a["death"]) if a and a["death"] else None,  # 5 hijri century of author's death
                "" if is_generic(wk) else wk,            # 6 groups volumes / editions ("" = never group)
                int(it.get("downloads") or 0),           # 7 popularity
                first(it.get("date"))[:4],               # 8 year of upload/publication
                "idara" if ident in account_maslak else "archive",  # 9 source (a listed account shows under its own name)
                title[:200] if display != title else "",  # 10 original uploaded title (for search)
                display_source[:200] if display != display_source else "",  # 11 source-language display title
            ])
        tg_count = 0
        for b in tg_books:
            title = telegram.book_title(b)
            if telegram.language_of(title + " " + b["caption"][:200]) != lang or f"tg:{b['post']}" in seen:
                continue
            seen.add(f"tg:{b['post']}")
            display = clean_title(title) or title
            tg_fann = detect_fann(title, b["caption"][:300])
            a, tg_author, tg_maslak = attribute("", title + " " + b["caption"][:300], tg_fann, authors, uploaders)
            wk = work_key(display)
            records.append([
                f"tg:{b['post']}", display[:200], tg_author,
                tg_fann, tg_maslak,
                century_of(a["death"]) if a and a["death"] else None,
                "" if is_generic(wk) else wk, b["views"], b["year"], "telegram",
                b["file"][:200], "", b["channel_title"][:80], b["size"],
            ])
            tg_count += 1
        print(f"  telegram books added: {tg_count}")
        site_count = 0
        by_ident = {r[0]: r for r in records}
        for b in site_books:
            if b["lang"] != lang or b["id"] in seen:
                continue
            arch = by_ident.get(b.get("archive_id") or "")
            if arch is not None:
                # the same archive.org upload: keep one entry, with the site's proper title and author
                if ARABIC_SCRIPT.search(b["title"]) and not ARABIC_SCRIPT.search(arch[1]):
                    arch[10] = arch[10] or arch[1]
                    arch[1] = b["title"][:200]
                if b["author"] and not arch[4]:
                    a2, name2, maslak2 = attribute(b["author"], b["title"], arch[3], authors, uploaders)
                    arch[2] = (name2 or arch[2])[:120]
                    arch[4] = maslak2 or b["site_maslak"]
                continue
            seen.add(b["id"])
            title = b["title"]
            display = title  # these sites give proper titles; clean_title would cut brackets etc.
            # a source that knows each book's fann (a hand-made list) gives it as "fann"
            site_fann = b.get("fann") or detect_fann(title + " " + b["alt_title"], b["genre"] + " " + b["description"][:200])
            if site_fann == "other" and b.get("fann_hint"):
                site_fann = b["fann_hint"]
            a, site_author, site_maslak = attribute(b["author"], title + " " + b["alt_title"], site_fann, authors, uploaders)
            if lang in ("en", "hi") and b["author"] and not is_uploader(b["author"], uploaders):
                site_author = b["author"]
            if a is not None and b.get("classical_unknown") and site_maslak in ("ahlesunnat", "mutaqaddimin"):
                # an Ahl-e-Sunnat or classical author's book on another group's site is usually that group's
                # translation or edition; with no translator named its maslak stays unidentified
                book_maslak = ""
            else:
                book_maslak = site_maslak or b["site_maslak"]
            if b.get("darsiyat"):
                darsi_ids.add(b["id"])
            if b.get("manuscript"):
                manuscript_ids.add(b["id"])
            wk = work_key(display)
            records.append([
                b["id"], display[:200], site_author[:120],
                site_fann,
                book_maslak,
                century_of(a["death"]) if a and a["death"] else None,
                "" if is_generic(wk) else wk, b.get("views") or 300, b["year"], b["source"],
                b["alt_title"][:200], "", b["site_label"], "", b["page"], b["pdf"], b["cover"], b.get("reader", ""),
            ])
            site_count += 1
        print(f"  other sites books added: {site_count}")
        records.sort(key=lambda r: -r[7])
        if lang == "ur" and titles_ur:
            # a checked Urdu name also serves the other copies/volumes grouped with that book;
            # each copy keeps its own volume number
            by_key = {r[6]: _VOL.sub("", titles_ur[r[0]]).strip() for r in records if r[0] in titles_ur and r[6]}
            for r in records:
                if r[0] in titles_ur:
                    name = titles_ur[r[0]]
                elif r[6] in by_key and not re.search(r"[\u0600-\u06FF]", r[1]):
                    vol = volume_of(r[10], r[1], r[0])
                    name = by_key[r[6]] + (f" جلد {vol}" if vol is not None else "")
                else:
                    continue
                if name != r[1]:
                    r[10] = r[10] or r[1]
                    r[1] = name
        for r in records:
            fix = corrections.get(r[0])
            if not fix:
                continue
            for col, i in (("title", 1), ("author", 2), ("fann", 3), ("maslak", 4)):
                v = (fix.get(col) or "").strip()
                if v:
                    if i == 1 and not r[10]:
                        r[10] = r[1]
                    r[i] = v
        # special sections: Darsiyat (marked by the source, or a syllabus text in the title), manuscripts, books about books
        names = {r[0]: (r[1], r[10] if len(r) > 10 else "", r[11] if len(r) > 11 else "") for r in records}
        darsi_ids.update(i for i, t in names.items() if is_darsi(*t))
        manuscript_ids.update(i for i, t in names.items() if is_manuscript(*t))
        sections = {
            "darsiyat": sorted(darsi_ids & names.keys()),
            "makhtutat": sorted(manuscript_ids & names.keys()),
            "taaruf": sorted(i for i, t in names.items() if is_taaruf(*t)),
        }
        with open(os.path.join(OUT, f"sections-{lang}.json"), "w", encoding="utf-8") as f:
            json.dump(sections, f, ensure_ascii=False, separators=(",", ":"))
        with open(os.path.join(OUT, f"books-{lang}.json"), "w", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False, separators=(",", ":"))
        # small first file (most-read books) so the page shows something at once on slow networks
        with open(os.path.join(OUT, f"books-{lang}-top.json"), "w", encoding="utf-8") as f:
            # Ahl-e-Sunnat (and classical) books first, so the first screen is never filled by other sources' view counts
            pref = {"ahlesunnat": 0, "mutaqaddimin": 0, "": 1, "none": 1}
            top = sorted(records, key=lambda r: pref.get(r[4] or "", 2))[:1500]
            json.dump(top, f, ensure_ascii=False, separators=(",", ":"))
        by_work = {}
        for row in records:
            group = by_work.setdefault(row[6] or row[0], {"fann": row[3], "maslak": "", "century": None})
            if not group["maslak"] and row[4]:
                group["maslak"] = row[4]
            if group["century"] is None and row[5]:
                group["century"] = row[5]
        fann_counts = Counter(g["fann"] for g in by_work.values())
        maslak_counts = Counter(g["maslak"] or "none" for g in by_work.values())
        century_counts = Counter(str(g["century"]) for g in by_work.values() if g["century"])
        meta["languages"][lang] = {
            "label": label,
            "count": len(records),
            "group_count": len(by_work),
            "fann_counts": dict(fann_counts),
            "maslak_counts": dict(maslak_counts),
            "century_counts": dict(century_counts),
            "section_counts": {k: len(v) for k, v in sections.items()},
            "source_counts": dict(Counter(r[9] for r in records)),
            "unmatched_creators_top": [[name, count, unmatched_samples[name]] for name, count in unmatched_creators.most_common(30)],
        }
        with open(os.path.join(OUT, f"books-{lang}.json"), "rb") as f:
            full_bytes = f.read()
        with open(os.path.join(OUT, f"books-{lang}-top.json"), "rb") as f:
            top_bytes = f.read()
        full_gzip_bytes = len(gzip.compress(full_bytes, mtime=0))
        top_gzip_bytes = len(gzip.compress(top_bytes, mtime=0))
        meta["languages"][lang].update({
            "full_bytes": len(full_bytes),
            "full_gzip_bytes": full_gzip_bytes,
            "top_bytes": len(top_bytes),
            "top_gzip_bytes": top_gzip_bytes,
        })
        print(f"  saved {len(records)} records / {len(by_work)} groups; full {len(full_bytes):,} B / {full_gzip_bytes:,} B gzip; "
              f"top index {len(top_bytes):,} B / {top_gzip_bytes:,} B gzip")
        if by_work:
            none_pct = 100 * maslak_counts.get("none", 0) / len(by_work)
            other_pct = 100 * fann_counts.get("other", 0) / len(by_work)
            print(f"  maslak none: {none_pct:.1f}% | fann other: {other_pct:.1f}%")
        if unmatched_creators:
            print(f"  unmatched creator labels ({sum(unmatched_creators.values())} records; top 30):")
            for name, count in unmatched_creators.most_common(30):
                print(f"    {count:>6}  {name}")
    with open(os.path.join(OUT, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    site = "https://abuameerkhusraw.github.io/al-maktaba-al-basiqa/"
    with open(os.path.join(os.path.dirname(OUT), "sitemap.xml"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                f'<url><loc>{site}</loc><lastmod>{meta["updated"]}</lastmod><changefreq>weekly</changefreq></url>\n</urlset>\n')


if __name__ == "__main__":
    main()
