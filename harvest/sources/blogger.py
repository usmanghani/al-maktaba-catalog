"""Book sites built on Blogger (ataunnabi.com, aswajabooks.com): every post is read through the
Blogger JSON feed, 150 at a time. A post counts as a book when it links a PDF, an archive.org
item or a Google Drive file; the title is the post title."""
import html
import json
import re
import urllib.parse

from .common import get

ARCHIVE = re.compile(r"https?://(?:www\.)?archive\.org/(?:download|details|embed)/([^/\"'?#\s]+)")
PDF = re.compile(r'href="(https?://[^"]+?\.pdf)"', re.I)
DRIVE = re.compile(r"https?://drive\.google\.com/file/d/([\w-]{20,})")
URDU = re.compile(r"[ٹڈڑںےۓہھگچپژ]")
AUTHOR = re.compile(r"(?:✍️|المؤلف\s*:|مصنف\s*:)\s*(.+?)\s+(?:موضوع|صفحات|سال|عدد الصفحات|المحقق|الناشر|$)")
YEAR = re.compile(r"(?:سالِ? اشاعت\s*(\d{4}))|(?:(\d{4})\s*م\b)")
BY = re.compile(r"\s+by\s+(.{3,120})$", re.I)   # "Name / نام by مصنف" in the post title
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def _text(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def entry_to_book(e, key):
    title = _text(e.get("title", {}).get("$t", ""))
    content = e.get("content", {}).get("$t", "") or e.get("summary", {}).get("$t", "")
    pdf, drive, arch = PDF.search(content), DRIVE.search(content), ARCHIVE.search(content)
    if not title or not (pdf or drive or arch):
        return None
    text = _text(content)
    author = AUTHOR.search(text)
    author = author.group(1).strip(" -–:")[:120] if author else ""
    by = BY.search(title)
    if by:   # the post title names the author after "by": show it as the author, not in the title
        title, author = title[:by.start()].strip(" -–/"), author or by.group(1).strip(" -–:")
    year = YEAR.search(text.translate(ARABIC_DIGITS))
    link = next((l["href"] for l in e.get("link", []) if l.get("rel") == "alternate"), "")
    thumb = (e.get("media$thumbnail") or {}).get("url", "")
    archive_id = urllib.parse.unquote(arch.group(1)) if arch else ""
    if archive_id:
        reader, download = f"https://archive.org/embed/{archive_id}", (pdf.group(1) if pdf else f"https://archive.org/download/{archive_id}")
    elif drive:
        reader, download = f"https://drive.google.com/file/d/{drive.group(1)}/preview", f"https://drive.google.com/uc?export=download&id={drive.group(1)}"
    else:
        reader, download = "", pdf.group(1)
    return {
        "id": f"{key}:" + (re.sub(r"^https?://[^/]+/|\.html$", "", link).replace("/", "-") if link else title[:40]),
        "title": title,
        "alt_title": "",
        "author": author,
        "genre": " ".join(c.get("term", "") for c in e.get("category", [])),
        "description": text[:400],
        "cover": re.sub(r"/s72(-[\w-]+)?/", "/s400/", re.sub(r"=s72-c$", "=s400", thumb)),
        "page": link.replace("http://", "https://"),
        "pdf": download,
        "reader": reader,
        "archive_id": archive_id,
        "lang": "ur" if URDU.search(title + " " + text[:200]) else "ar",
        "year": next((g for g in year.groups() if g), "") if year else "",
    }


def harvest_site(site, key):
    out, start = [], 1
    while True:
        raw = get(f"{site}/feeds/posts/default?alt=json&max-results=150&start-index={start}")
        try:
            entries = json.loads(raw)["feed"].get("entry", []) if raw else []
        except ValueError:
            entries = []
        if not entries:
            break
        out += [b for b in (entry_to_book(e, key) for e in entries) if b]
        start += len(entries)
    print(f"  {key}: {len(out)} book posts")
    return out


class Site:
    def __init__(self, site, key):
        self.site, self.key = site, key

    def harvest(self):
        return harvest_site(self.site, self.key)
