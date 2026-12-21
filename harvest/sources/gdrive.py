"""Public Google Drive folders of books, listed in data/gdrive-folders.csv (folder id, maslak, darsiyat,
note). Each folder is read through Drive's public folder view (embeddedfolderview, no sign-in), down
through its sub-folders; every PDF becomes a book that opens in Drive's own viewer, with a download
link. A sub-folder's name gives the fann when the title names none (e.g. a folder named «نحو»)."""
import csv
import html as htmlmod
import os
import re
import time

from .common import get

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
URDU = re.compile(r"[ٹڈڑںےۓہھگچپژ]")
ARABIC = re.compile(r"[؀-ۿ]")
MAX_FOLDERS = int(os.environ.get("GDRIVE_MAX_FOLDERS", "400"))
# words in a folder name -> fann (first match wins)
FOLDER_FANN = [
    ("جرح", "usul_hadith"), ("اصول حدیث", "usul_hadith"), ("اصول حديث", "usul_hadith"),
    ("اصول فقه", "usul_fiqh"), ("اصول فقہ", "usul_fiqh"), ("اصول تفسیر", "quran"), ("اصول تفسير", "quran"),
    ("تفسير", "tafsir"), ("تفسیر", "tafsir"), ("حديث", "hadith"), ("حدیث", "hadith"),
    ("ميراث", "fiqh"), ("میراث", "fiqh"), ("فقه", "fiqh"), ("فقہ", "fiqh"),
    ("عقائد", "aqaid"), ("كلام", "aqaid"), ("کلام", "aqaid"), ("مناظر", "mantiq"),
    ("منطق", "mantiq"), ("فلسف", "mantiq"), ("نحو", "nahw"), ("صرف", "nahw"),
    ("بلاغ", "lugha"), ("لغات", "lugha"), ("قوامیس", "lugha"), ("ادب", "lugha"),
    ("سیرت", "seerah"), ("سيرة", "seerah"), ("تاریخ", "tareekh"), ("تاريخ", "tareekh"),
]


def load_folders():
    path = os.path.join(ROOT, "data", "gdrive-folders.csv")
    with open(path, encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if (r.get("folder") or "").strip()]


def list_folder(fid):
    """(files, sub-folders) of one public folder: lists of (id, name)."""
    page = get(f"https://drive.google.com/embeddedfolderview?id={fid}#list")
    files, folders = [], []
    for block in page.split('class="flip-entry"')[1:]:
        link = re.search(r'href="(https://drive\.google\.com/[^"]+)"', block)
        name = re.search(r'class="flip-entry-title">([^<]*)<', block)
        if not link or not name:
            continue
        url, title = htmlmod.unescape(link.group(1)), htmlmod.unescape(name.group(1)).strip()
        m = re.search(r"/folders/([\w-]+)", url)
        if m:
            folders.append((m.group(1), title))
            continue
        m = re.search(r"/file/d/([\w-]+)", url)
        if m:
            files.append((m.group(1), title))
    return files, folders


def folder_fann(path):
    for name in reversed(path):
        for key, fann in FOLDER_FANN:
            if key in name:
                return fann
    return ""


def harvest():
    out, seen = [], set()
    for item in load_folders():
        root = item["folder"].strip()
        queue, read = [(root, [])], 0
        while queue and read < MAX_FOLDERS:
            fid, path = queue.pop(0)
            if fid in seen:
                continue
            seen.add(fid)
            time.sleep(0.5)
            files, folders = list_folder(fid)
            read += 1
            queue.extend((sub, path + [name]) for sub, name in folders)
            for file_id, name in files:
                if not name.lower().endswith(".pdf"):
                    continue
                title = re.sub(r"\.pdf$", "", name, flags=re.I)
                title = re.sub(r"[_]+", " ", title).strip()
                if not re.search(r"[^\W\d_]", title) and path:
                    # a file named only by number: the folder it sits in names the book
                    title = f"{path[-1].strip()} ({title})"
                lang = item.get("lang") or ("ur" if URDU.search(title) or "اردو" in title
                                            else "ar" if ARABIC.search(title) else "ur")
                out.append({
                    "id": f"gdrive:{file_id}",
                    "title": title,
                    "alt_title": "",
                    "author": "",
                    "genre": " ".join(path),
                    "description": " › ".join(path),
                    "cover": f"https://drive.google.com/thumbnail?id={file_id}&sz=w320",
                    "page": f"https://drive.google.com/file/d/{file_id}/view",
                    "pdf": f"https://drive.google.com/uc?export=download&id={file_id}",
                    "reader": f"https://drive.google.com/file/d/{file_id}/preview",
                    "lang": lang,
                    "year": "",
                    "site_maslak_override": item.get("maslak", ""),
                    "darsiyat": (item.get("darsiyat") or "").strip() == "1",
                    "fann_hint": folder_fann(path),
                })
        print(f"  gdrive {root}: read {read} folders")
    return out
