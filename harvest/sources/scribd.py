"""Scribd (scribd.com) books added by hand: Scribd's rules do not allow its search or its files to be
read by a program, and its downloads need a Scribd account, so books come only from the list in
data/scribd.csv (one Scribd document address a row). Each entry opens in Scribd's own embedded
reader and links to the document page; nothing is downloaded."""
import csv
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def harvest():
    path = os.path.join(ROOT, "data", "scribd.csv")
    out = []
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            m = re.search(r"scribd\.com/(?:document|doc|book)/(\d+)", r.get("url") or "")
            if not m or not (r.get("title") or "").strip():
                continue
            num = m.group(1)
            out.append({
                "id": "scribd:" + num,
                "title": r["title"].strip(),
                "alt_title": "",
                "author": (r.get("author") or "").strip(),
                "genre": "",
                "description": (r.get("note") or "").strip(),
                "cover": "",
                "page": f"https://www.scribd.com/document/{num}/",
                "pdf": "",
                "reader": f"https://www.scribd.com/embeds/{num}/content?start_page=1&view_mode=scroll",
                "lang": (r.get("lang") or "ur").strip(),
                "year": "",
                "fann": (r.get("fann") or "").strip(),
                "site_maslak_override": (r.get("maslak") or "").strip(),
            })
    return out
