"""Book files posted in public Telegram channels, read from the channels' public web preview
(https://t.me/s/<channel>). Only links are kept: each book opens in Telegram at its own post.

Channels are listed in data/telegram.csv. Groups and private channels have no public preview,
so they cannot be listed here.
"""
import csv
import html
import os
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = "Mozilla/5.0 (compatible; AlMaktabaAlBasiqa/1.0; +https://abuameerkhusraw.github.io/al-maktaba-al-basiqa/)"
BOOK_EXT = re.compile(r"\.(pdf|docx?|epub)$", re.I)
URDU_LETTERS = re.compile(r"[ٹڈڑںےۓہھگچپژک]")
ARABIC_SCRIPT = re.compile(r"[؀-ۿ]")

_MSG = re.compile(r'<div class="tgme_widget_message_wrap.*?(?=<div class="tgme_widget_message_wrap|\Z)', re.S)
_POST = re.compile(r'data-post="([^"]+)"')
_DOC_TITLE = re.compile(r'class="tgme_widget_message_document_title[^"]*"[^>]*>(.*?)</div>', re.S)
_DOC_EXTRA = re.compile(r'class="tgme_widget_message_document_extra[^"]*"[^>]*>(.*?)</div>', re.S)
_TEXT = re.compile(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', re.S)
_VIEWS = re.compile(r'class="tgme_widget_message_views">([^<]+)<')
_DATE = re.compile(r'<time datetime="(\d{4})-')
_CH_TITLE = re.compile(r'class="tgme_channel_info_header_title"[^>]*>(?:<span[^>]*>)?(.*?)</', re.S)


CHANNEL_MASLAK = {}


def load_channels():
    path = os.path.join(ROOT, "data", "telegram.csv")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if (r.get("channel") or "").strip()]
    for r in rows:
        CHANNEL_MASLAK[r["channel"].strip()] = (r.get("maslak") or "").strip()
    return [r["channel"].strip() for r in rows]


def _text(fragment):
    s = re.sub(r"<br\s*/?>", "\n", fragment or "")
    return html.unescape(re.sub(r"<[^>]+>", "", s)).strip()


def _views(s):
    s = (s or "").strip().upper()
    m = re.match(r"([\d.]+)([KM]?)", s)
    if not m:
        return 0
    return int(float(m.group(1)) * {"": 1, "K": 1_000, "M": 1_000_000}[m.group(2)])


def _get(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en"})
            with urllib.request.urlopen(req, timeout=40) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # network hiccup or rate limit: wait and retry
            if i == tries - 1:
                print(f"    telegram: {url} failed: {e}")
                return ""
            time.sleep(3 * (i + 1))
    return ""


def channel_books(channel, max_pages):
    """Newest-first walk through a channel's preview pages; returns (channel title, [book posts])."""
    books, before, title = [], None, ""
    stats = {"pages": 0, "messages": 0, "documents": 0, "other_ext": {}}
    for _ in range(max_pages):
        page = _get(f"https://t.me/s/{channel}" + (f"?before={before}" if before else ""))
        if not page:
            break
        stats["pages"] += 1
        if stats["pages"] == 1 and "tgme_widget_message" not in page:
            stats["note"] = re.sub(r"\s+", " ", _text(page))[:160]
        if not title:
            m = _CH_TITLE.search(page)
            title = _text(m.group(1)) if m else channel
        ids = []
        for block in _MSG.findall(page):
            pm = _POST.search(block)
            if not pm:
                continue
            post = pm.group(1)
            try:
                ids.append(int(post.rsplit("/", 1)[1]))
            except ValueError:
                continue
            stats["messages"] += 1
            dm = _DOC_TITLE.search(block)
            if not dm:
                continue
            stats["documents"] += 1
            fname = _text(dm.group(1))
            size = _text(_DOC_EXTRA.search(block).group(1)) if _DOC_EXTRA.search(block) else ""
            # files posted without an extension are usually PDFs named after the book
            no_ext = "." not in fname[-6:] and re.search(r"\d\s*(MB|KB)", size)
            if not BOOK_EXT.search(fname) and not no_ext:
                ext = (fname.rsplit(".", 1)[-1] if "." in fname else "(none)")[:8].lower()
                stats["other_ext"][ext] = stats["other_ext"].get(ext, 0) + 1
                continue
            tm, vm, ym, em = _TEXT.search(block), _VIEWS.search(block), _DATE.search(block), _DOC_EXTRA.search(block)
            books.append({
                "post": post,
                "file": fname,
                "size": _text(em.group(1)) if em else "",
                "caption": _text(tm.group(1)) if tm else "",
                "views": _views(vm.group(1) if vm else ""),
                "year": ym.group(1) if ym else "",
            })
        if not ids or min(ids) <= 1:
            break
        before = min(ids)
        time.sleep(0.5)
    channel_books.stats[channel] = stats
    return title, books


channel_books.stats = {}


def harvest(max_pages=30, workers=6):
    channels = load_channels()
    out = []
    print(f"Harvesting Telegram ({len(channels)} channels, up to {max_pages} pages each)")
    with ThreadPoolExecutor(workers) as ex:
        for ch, (title, books) in zip(channels, ex.map(lambda c: channel_books(c, max_pages), channels)):
            st = channel_books.stats.get(ch, {})
            print(f"  {ch}: {len(books)} books | pages {st.get('pages')} messages {st.get('messages')} "
                  f"documents {st.get('documents')} other {st.get('other_ext')} {st.get('note', '')}")
            for b in books:
                b["channel"], b["channel_title"] = ch, title
            out.extend(books)
    return out


def book_title(b):
    """Caption's first line when it names the book in Arabic script, else the file name."""
    first = next((l.strip() for l in b["caption"].splitlines() if l.strip()), "")
    first = re.sub(r"^[\W_]+|[\W_]+$", "", first)
    if first and ARABIC_SCRIPT.search(first) and len(first) <= 120 and not first.startswith("http"):
        return first
    name = BOOK_EXT.sub("", b["file"])
    return re.sub(r"[_\-.]+", " ", name).strip()


def language_of(text):
    if URDU_LETTERS.search(text):
        return "ur"
    if ARABIC_SCRIPT.search(text):
        return "ar"
    return "ur"  # Roman titles are nearly always Urdu books
