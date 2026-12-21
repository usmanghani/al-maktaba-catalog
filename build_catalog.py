#!/usr/bin/env python3
"""Build a normalized SQLite + FTS5 catalog from Al-Maktaba al-Basiqa site data.

Source data (JSON) is published by the upstream project:
https://github.com/abuameerkhusraw/al-maktaba-al-basiqa
https://abuameerkhusraw.github.io/al-maktaba-al-basiqa/data/

Usage:
  python3 build_catalog.py --out catalog.sqlite            # uses local site/data from vendored harvest
  python3 build_catalog.py --data-dir site/data --out catalog.sqlite
  python3 build_catalog.py --download-upstream --out catalog.sqlite  # bootstrap full upstream JSON
"""

from __future__ import annotations

import argparse
import csv
import datetime as _dt
import json
import os
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

BASE_URL = "https://abuameerkhusraw.github.io/al-maktaba-al-basiqa/data"
AUTHORS_URL = "https://raw.githubusercontent.com/abuameerkhusraw/al-maktaba-al-basiqa/main/data/authors.csv"
ATTRIBUTION = (
    "Al-Maktaba al-Basiqa — Abu Ameer Khusraw "
    "(https://github.com/abuameerkhusraw/al-maktaba-al-basiqa)"
)

SCHEMA = """
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE languages (
    lang TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    sort_order INTEGER NOT NULL,
    meta_json TEXT NOT NULL
);

CREATE TABLE authors (
    display TEXT PRIMARY KEY,
    maslak TEXT NOT NULL DEFAULT '',
    death_hijri INTEGER,
    works TEXT NOT NULL DEFAULT '',
    variants TEXT NOT NULL DEFAULT ''
);

CREATE TABLE books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT UNIQUE NOT NULL,
    lang TEXT NOT NULL,
    book_id TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    fann TEXT NOT NULL DEFAULT '',
    maslak TEXT NOT NULL DEFAULT '',
    century INTEGER,
    work_key TEXT NOT NULL DEFAULT '',
    downloads INTEGER NOT NULL DEFAULT 0,
    year TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    alt_title TEXT NOT NULL DEFAULT '',
    source_label TEXT NOT NULL DEFAULT '',
    channel_title TEXT NOT NULL DEFAULT '',
    size TEXT NOT NULL DEFAULT '',
    page TEXT NOT NULL DEFAULT '',
    pdf TEXT NOT NULL DEFAULT '',
    cover TEXT NOT NULL DEFAULT '',
    reader TEXT NOT NULL DEFAULT '',
    UNIQUE (lang, book_id)
);

CREATE TABLE sections (
    lang TEXT NOT NULL,
    section TEXT NOT NULL,
    uid TEXT NOT NULL,
    PRIMARY KEY (lang, section, uid)
);

CREATE VIRTUAL TABLE books_fts USING fts5(
    title, author, alt_title, source_label, book_id,
    tokenize = 'unicode61 remove_diacritics 2'
);
"""

INDEXES = """
CREATE INDEX idx_books_lang_downloads ON books (lang, downloads DESC);
CREATE INDEX idx_books_lang_fann ON books (lang, fann);
CREATE INDEX idx_books_lang_maslak ON books (lang, maslak);
CREATE INDEX idx_books_lang_century ON books (lang, century);
CREATE INDEX idx_books_lang_source ON books (lang, source);
CREATE INDEX idx_books_lang_work ON books (lang, work_key);
CREATE INDEX idx_books_lang_author ON books (lang, author);
CREATE INDEX idx_sections_lang_section ON sections (lang, section);
"""


def _fetch(url: str, path: Path, retries: int = 3) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    last_error: Optional[Exception] = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "maktaba-catalog/0.1"})
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = resp.read()
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
            return
        except Exception as exc:  # network errors
            last_error = exc
            time.sleep(1 + attempt)
    raise RuntimeError(f"failed to fetch {url}: {last_error}")


def ensure_data(
    data_dir: Path,
    base_url: str = BASE_URL,
    refresh: bool = False,
    fetch_authors: bool = True,
    authors_url: str = AUTHORS_URL,
) -> None:
    """Make sure meta.json, per-language JSON files, and authors.csv exist locally."""
    data_dir.mkdir(parents=True, exist_ok=True)
    meta_path = data_dir / "meta.json"
    if refresh or not meta_path.exists():
        _fetch(base_url.rstrip("/") + "/meta.json", meta_path)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    langs = list(meta.get("languages", {}).keys())
    if not langs:
        langs = ["ur", "ar", "en", "hi"]
    for lang in langs:
        for name in (f"books-{lang}.json", f"sections-{lang}.json"):
            path = data_dir / name
            if refresh or not path.exists():
                _fetch(base_url.rstrip("/") + "/" + name, path)
    if fetch_authors:
        authors_path = data_dir / "authors.csv"
        if refresh or not authors_path.exists():
            try:
                _fetch(authors_url, authors_path, retries=2)
            except Exception as exc:  # enrichment is optional
                print(f"warning: could not fetch authors.csv: {exc}", file=sys.stderr)


def _int_or_zero(value: Any) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _century(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _s(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _record_to_book(lang: str, record: List[Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(record, list) or len(record) < 10:
        return None
    source = _s(record[9])
    channel_title = ""
    size = ""
    if source == "telegram" and len(record) >= 14:
        channel_title = _s(record[12])
        size = _s(record[13])
    page = pdf = cover = reader = ""
    if len(record) >= 18:
        page = _s(record[14])
        pdf = _s(record[15])
        cover = _s(record[16])
        reader = _s(record[17])
    book_id = _s(record[0])
    if not book_id:
        return None
    return {
        "uid": lang + ":" + book_id,
        "lang": lang,
        "book_id": book_id,
        "title": _s(record[1]),
        "author": _s(record[2]),
        "fann": _s(record[3]),
        "maslak": _s(record[4]),
        "century": _century(record[5]),
        "work_key": _s(record[6]),
        "downloads": _int_or_zero(record[7]),
        "year": _s(record[8]),
        "source": source,
        "alt_title": _s(record[10]) if len(record) > 10 else "",
        "source_label": _s(record[11]) if len(record) > 11 else "",
        "channel_title": channel_title,
        "size": size,
        "page": page,
        "pdf": pdf,
        "cover": cover,
        "reader": reader,
    }


def _load_authors(path: Path) -> List[Tuple[str, str, Optional[int], str, str]]:
    rows: List[Tuple[str, str, Optional[int], str, str]] = []
    if not path.is_file():
        return rows
    with open(path, "r", encoding="utf-8", newline="") as handle:
        for raw in csv.DictReader(handle):
            display = (raw.get("display") or "").strip()
            if not display:
                continue
            death = (raw.get("death_hijri") or "").strip()
            death_hijri = int(death) if death.isdigit() else None
            rows.append(
                (
                    display,
                    (raw.get("maslak") or "").strip(),
                    death_hijri,
                    (raw.get("works") or "").strip(),
                    (raw.get("variants") or "").strip(),
                )
            )
    return rows


def build_catalog(
    data_dir: Path, out_path: Path, authors_csv: Optional[Path] = None
) -> Dict[str, Any]:
    """Build the SQLite catalog atomically; returns a small summary."""
    data_dir = Path(data_dir)
    out_path = Path(out_path)
    authors_path = Path(authors_csv) if authors_csv else (data_dir / "authors.csv")
    meta_path = data_dir / "meta.json"
    if not meta_path.exists():
        raise FileNotFoundError(f"missing {meta_path}; run ensure_data() or pass --data-dir")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    lang_meta = meta.get("languages", {})
    if not isinstance(lang_meta, dict) or not lang_meta:
        raise ValueError("meta.json has no languages")
    langs = list(lang_meta.keys())

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(out_path.name + ".tmp")
    if tmp_path.exists():
        tmp_path.unlink()

    started = time.time()
    con = sqlite3.connect(str(tmp_path))
    con.execute("PRAGMA journal_mode = OFF")
    con.execute("PRAGMA synchronous = OFF")
    con.executescript(SCHEMA)

    totals: Dict[str, int] = {}
    for order, lang in enumerate(langs):
        info = lang_meta.get(lang) or {}
        label = _s(info.get("label") or lang)
        con.execute(
            "INSERT INTO languages (lang, label, sort_order, meta_json) VALUES (?, ?, ?, ?)",
            (lang, label, order, json.dumps(info, ensure_ascii=False)),
        )
        books_path = data_dir / f"books-{lang}.json"
        if not books_path.exists():
            raise FileNotFoundError(f"missing {books_path}")
        records = json.loads(books_path.read_text(encoding="utf-8"))
        # Deduplicate by book_id inside a language, keeping the most-downloaded row.
        by_id: Dict[str, Dict[str, Any]] = {}
        for record in records:
            book = _record_to_book(lang, record)
            if book is None:
                continue
            previous = by_id.get(book["book_id"])
            if previous is None or book["downloads"] > previous["downloads"]:
                by_id[book["book_id"]] = book
        ordered = sorted(by_id.values(), key=lambda b: (-b["downloads"], b["book_id"]))
        fts_rows: List[Tuple[int, str, str, str, str, str]] = []
        for book in ordered:
            cur = con.execute(
                "INSERT INTO books (uid, lang, book_id, title, author, fann, maslak, century, "
                "work_key, downloads, year, source, alt_title, source_label, channel_title, "
                "size, page, pdf, cover, reader) "
                "VALUES (:uid, :lang, :book_id, :title, :author, :fann, :maslak, :century, "
                ":work_key, :downloads, :year, :source, :alt_title, :source_label, "
                ":channel_title, :size, :page, :pdf, :cover, :reader)",
                book,
            )
            fts_rows.append(
                (
                    cur.lastrowid,
                    book["title"],
                    book["author"],
                    book["alt_title"],
                    book["source_label"],
                    book["book_id"],
                )
            )
        con.executemany(
            "INSERT INTO books_fts (rowid, title, author, alt_title, source_label, book_id) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            fts_rows,
        )

        sections_path = data_dir / f"sections-{lang}.json"
        if sections_path.exists():
            sections = json.loads(sections_path.read_text(encoding="utf-8"))
            if isinstance(sections, dict):
                rows = []
                for section, ids in sections.items():
                    if not isinstance(ids, list):
                        continue
                    for book_id in ids:
                        book_id = _s(book_id)
                        if book_id in by_id:
                            rows.append((lang, _s(section), lang + ":" + book_id))
                con.executemany(
                    "INSERT OR IGNORE INTO sections (lang, section, uid) VALUES (?, ?, ?)",
                    rows,
                )

        totals[lang] = len(ordered)

    author_rows = _load_authors(authors_path)
    if author_rows:
        con.executemany(
            "INSERT OR REPLACE INTO authors (display, maslak, death_hijri, works, variants) "
            "VALUES (?, ?, ?, ?, ?)",
            author_rows,
        )

    meta_rows = {
        "updated": _s(meta.get("updated")),
        "built_at": _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_url": BASE_URL,
        "attribution": ATTRIBUTION,
        "language_order": json.dumps(langs),
    }
    con.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", list(meta_rows.items()))
    con.executescript(INDEXES)
    con.execute("INSERT INTO books_fts(books_fts) VALUES ('optimize')")
    con.execute("ANALYZE")
    con.commit()
    con.close()
    os.replace(tmp_path, out_path)

    return {
        "path": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "updated": meta_rows["updated"],
        "built_at": meta_rows["built_at"],
        "languages": totals,
        "authors": len({row[0] for row in author_rows}),
        "total_books": sum(totals.values()),
        "seconds": round(time.time() - started, 2),
    }


def main(argv: Optional[Iterable[str]] = None) -> int:
    repo_root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--data-dir",
        default=str(repo_root / "site" / "data"),
        help="directory holding meta.json, books-<lang>.json, sections-<lang>.json from the vendored daily harvest",
    )
    parser.add_argument("--out", default="catalog.sqlite", help="output SQLite path (default: catalog.sqlite)")
    parser.add_argument("--base-url", default=BASE_URL, help="upstream data base URL (only for --download-upstream)")
    parser.add_argument("--authors-csv", default=None, help="path to data/authors.csv (default: site/data/authors.csv, then data/authors.csv)")
    parser.add_argument("--authors-url", default=AUTHORS_URL, help="upstream authors.csv URL (only for --download-upstream)")
    parser.add_argument(
        "--download-upstream", "--refresh", dest="download_upstream", action="store_true",
        help="bootstrap from the published upstream JSON index (explicit full-index download only)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    data_dir = Path(args.data_dir)
    authors_csv: Optional[Path] = Path(args.authors_csv) if args.authors_csv else None
    if authors_csv is None:
        for candidate in (data_dir / "authors.csv", repo_root / "data" / "authors.csv"):
            if candidate.is_file():
                authors_csv = candidate
                break
    if args.download_upstream:
        ensure_data(
            data_dir,
            args.base_url,
            refresh=True,
            fetch_authors=authors_csv is None or not (data_dir / "authors.csv").is_file(),
            authors_url=args.authors_url,
        )
        if authors_csv is None and (data_dir / "authors.csv").is_file():
            authors_csv = data_dir / "authors.csv"
    elif not (data_dir / "meta.json").is_file():
        raise SystemExit(
            f"missing {data_dir / 'meta.json'}; run harvest/harvest.py or refresh_index.py "
            "(or pass --download-upstream to bootstrap the published upstream index)"
        )
    summary = build_catalog(data_dir, Path(args.out), authors_csv=authors_csv)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
