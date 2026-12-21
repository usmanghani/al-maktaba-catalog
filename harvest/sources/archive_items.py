"""archive.org items that hold many books as separate files (e.g. RidawiStudentPack,
alahazrat-urdu-books): each PDF inside the item becomes its own book. Items are listed in
data/archive-items.csv (darsiyat=1 marks a madrasa syllabus collection). An item with no PDF
becomes one entry linking to the item page."""
import csv
import json
import os
import re
import urllib.parse

from .common import get

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
URDU = re.compile(r"[ٹڈڑںےۓہھگچپژ]")
ARABIC = re.compile(r"[؀-ۿ]")


def load_items():
    path = os.path.join(ROOT, "data", "archive-items.csv")
    with open(path, encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if (r.get("identifier") or "").strip()]


def title_from_file(name):
    base = name.rsplit("/", 1)[-1]
    base = re.sub(r"\.pdf$", "", base, flags=re.I)
    return re.sub(r"[_\-]+", " ", base).strip()


def harvest():
    out = []
    for item in load_items():
        ident = item["identifier"].strip()
        raw = get(f"https://archive.org/metadata/{ident}")
        try:
            meta = json.loads(raw) if raw else {}
        except ValueError:
            meta = {}
        files = [f for f in meta.get("files", []) if f.get("name", "").lower().endswith(".pdf")
                 and not f["name"].lower().endswith("_text.pdf") and f.get("source") == "original"]
        for f in files:
            name = f["name"]
            title = (f.get("title") or "").strip() or title_from_file(name)
            path = "/".join(urllib.parse.quote(p) for p in name.split("/"))
            lang = item.get("lang") or ("ur" if URDU.search(title) else "ar" if ARABIC.search(title) else "ur")
            out.append({
                "id": f"archivefile:{ident}/{name}"[:220],
                "title": title,
                "alt_title": "",
                "author": "",
                "genre": item.get("note", ""),
                "description": "",
                "cover": f"https://archive.org/services/img/{ident}",
                "page": f"https://archive.org/details/{ident}/{path}",
                "pdf": f"https://archive.org/download/{ident}/{path}",
                "reader": f"https://archive.org/embed/{ident}/{path}",
                "lang": lang,
                "year": "",
                "site_maslak_override": item.get("maslak", ""),
                "darsiyat": (item.get("darsiyat") or "").strip() == "1",
            })
        if not files and meta.get("metadata"):
            # no PDF inside (only images or an archive file): one entry that opens the item page
            title = (item.get("note") or meta["metadata"].get("title") or ident).strip()
            out.append({
                "id": f"archivefile:{ident}"[:220],
                "title": title,
                "alt_title": "",
                "author": "",
                "genre": item.get("note", ""),
                "description": "",
                "cover": f"https://archive.org/services/img/{ident}",
                "page": f"https://archive.org/details/{ident}",
                "pdf": "",
                "reader": "",
                "lang": item.get("lang") or "ur",
                "year": "",
                "site_maslak_override": item.get("maslak", ""),
                "darsiyat": (item.get("darsiyat") or "").strip() == "1",
            })
        print(f"  archive item {ident}: {len(files)} PDF files")
    return out
