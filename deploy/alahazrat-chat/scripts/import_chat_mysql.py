#!/usr/bin/env python3
"""Create the chat clone's MySQL tables and load the exported JSONL files.

Runs on the DreamHost machine (Python 3.10) with PyMySQL on PYTHONPATH.
Environment variables:
  MAKTABA_MYSQL_HOST / PORT / USER / PASSWORD / DATABASE
  CHAT_EXPORT_DIR  directory containing *.jsonl.gz files
  CHAT_SEARCH_INDEX path to write search.sqlite
"""
from __future__ import annotations

import gzip
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "app"))

from maktaba.mysql_store import MySQLLibrary, connect, settings_from_env  # noqa: E402
from maktaba.search import build_from_library  # noqa: E402

DDL = [
    """
    CREATE TABLE IF NOT EXISTS catalog_meta (
        k VARCHAR(64) NOT NULL PRIMARY KEY,
        v LONGTEXT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS catalog_languages (
        lang VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL PRIMARY KEY,
        label VARCHAR(160) NOT NULL,
        sort_order INT NOT NULL,
        meta_json LONGTEXT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS catalog_authors (
        display VARCHAR(255) NOT NULL PRIMARY KEY,
        maslak VARCHAR(255) NOT NULL DEFAULT '',
        death_hijri INT NULL,
        works LONGTEXT NOT NULL,
        variants LONGTEXT NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS catalog_sections (
        lang VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
        section VARCHAR(128) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
        uid VARCHAR(512) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
        PRIMARY KEY (lang, section, uid)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS catalog_books (
        id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
        uid VARCHAR(512) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
        lang VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
        book_id VARCHAR(512) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
        title TEXT NOT NULL,
        author TEXT NOT NULL,
        fann VARCHAR(255) NOT NULL DEFAULT '',
        maslak VARCHAR(255) NOT NULL DEFAULT '',
        century INT NULL,
        work_key VARCHAR(255) NOT NULL DEFAULT '',
        downloads INT NOT NULL DEFAULT 0,
        year VARCHAR(32) NOT NULL DEFAULT '',
        source VARCHAR(64) NOT NULL DEFAULT '',
        alt_title TEXT NOT NULL,
        source_label VARCHAR(255) NOT NULL DEFAULT '',
        channel_title VARCHAR(255) NOT NULL DEFAULT '',
        size VARCHAR(64) NOT NULL DEFAULT '',
        page TEXT NOT NULL,
        pdf TEXT NOT NULL,
        cover TEXT NOT NULL,
        reader TEXT NOT NULL,
        UNIQUE KEY uq_catalog_uid (uid),
        UNIQUE KEY uq_catalog_lang_book (lang, book_id),
        KEY k_lang_downloads (lang, downloads),
        KEY k_lang_fann (lang, fann),
        KEY k_lang_maslak (lang, maslak),
        KEY k_lang_century (lang, century),
        KEY k_lang_source (lang, source),
        KEY k_lang_work (lang, work_key),
        KEY k_lang_author (lang, author(191))
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS library (
        lang VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
        book_id VARCHAR(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
        title TEXT NOT NULL,
        author TEXT NOT NULL,
        fann VARCHAR(255) NOT NULL DEFAULT '',
        maslak VARCHAR(255) NOT NULL DEFAULT '',
        century INT NULL,
        s3_prefix VARCHAR(512) NOT NULL DEFAULT '',
        original_key VARCHAR(512) NOT NULL DEFAULT '',
        original_size BIGINT NOT NULL DEFAULT 0,
        original_sha256 VARCHAR(128) NOT NULL DEFAULT '',
        text_key VARCHAR(512) NOT NULL DEFAULT '',
        text_chars INT NOT NULL DEFAULT 0,
        page_count INT NOT NULL DEFAULT 0,
        content_source VARCHAR(32) NOT NULL DEFAULT '',
        source VARCHAR(64) NOT NULL DEFAULT '',
        source_page TEXT NOT NULL,
        source_pdf TEXT NOT NULL,
        ingested_at VARCHAR(64) NOT NULL,
        page_aligned TINYINT NOT NULL DEFAULT 0,
        local_path VARCHAR(1024) NOT NULL DEFAULT '',
        PRIMARY KEY (lang, book_id),
        KEY k_library_source (source)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE IF NOT EXISTS library_pages (
        lang VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
        book_id VARCHAR(255) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NOT NULL,
        page_no INT NOT NULL,
        text MEDIUMTEXT NOT NULL,
        PRIMARY KEY (lang, book_id, page_no)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
]

BATCH = 500


def _rows(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def load(con, table: str, path: Path, columns: tuple, transform=None) -> int:
    if not path.exists():
        print(f"skip missing {path}", file=sys.stderr)
        return 0
    sql = f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join(['%s'] * len(columns))})"
    cur = con.cursor()
    cur.execute(f"DELETE FROM {table}")
    n = 0
    batch = []
    for row in _rows(path):
        vals = tuple(row.get(c) for c in columns)
        if transform:
            vals = transform(vals)
        batch.append(vals)
        n += 1
        if len(batch) >= BATCH:
            cur.executemany(sql, batch)
            batch = []
    if batch:
        cur.executemany(sql, batch)
    con.commit()
    print(f"loaded {n} into {table}", flush=True)
    return n


def main() -> int:
    export_dir = Path(os.environ.get("CHAT_EXPORT_DIR", "/home/wp_n7efp3/chat-import"))
    settings = settings_from_env()
    con = connect(settings)
    cur = con.cursor()
    for name in ("catalog_books", "catalog_sections", "catalog_authors", "catalog_languages",
                 "catalog_meta", "library_pages", "library"):
        cur.execute(f"DROP TABLE IF EXISTS {name}")
    for stmt in DDL:
        cur.execute(stmt)
    con.commit()

    cur.execute("DELETE FROM catalog_meta")
    if (export_dir / "catalog_meta.jsonl.gz").exists():
        cur.executemany("INSERT INTO catalog_meta (k,v) VALUES (%s,%s)",
                        [(r["key"], r["value"]) for r in _rows(export_dir / "catalog_meta.jsonl.gz")])
        con.commit()
        print("loaded catalog_meta", flush=True)
    load(con, "catalog_languages", export_dir / "catalog_languages.jsonl.gz",
         ("lang", "label", "sort_order", "meta_json"))
    load(con, "catalog_authors", export_dir / "catalog_authors.jsonl.gz",
         ("display", "maslak", "death_hijri", "works", "variants"))
    load(con, "catalog_sections", export_dir / "catalog_sections.jsonl.gz",
         ("lang", "section", "uid"))
    # catalog_books has 20 columns; use explicit names
    cols = ("uid", "lang", "book_id", "title", "author", "fann", "maslak", "century",
            "work_key", "downloads", "year", "source", "alt_title", "source_label",
            "channel_title", "size", "page", "pdf", "cover", "reader")
    load(con, "catalog_books", export_dir / "catalog_books.jsonl.gz", cols)
    lib_cols = ("lang", "book_id", "title", "author", "fann", "maslak", "century",
                "s3_prefix", "original_key", "original_size", "original_sha256",
                "text_key", "text_chars", "page_count", "content_source", "source",
                "source_page", "source_pdf", "ingested_at", "page_aligned", "local_path")
    load(con, "library", export_dir / "library.jsonl.gz", lib_cols)
    load(con, "library_pages", export_dir / "library_pages.jsonl.gz",
         ("lang", "book_id", "page_no", "text"))
    con.close()

    index_db = os.environ.get("CHAT_SEARCH_INDEX", "/home/wp_n7efp3/alahazrat-chat-data/search.sqlite")
    Path(index_db).parent.mkdir(parents=True, exist_ok=True)
    lib = MySQLLibrary(settings)
    result = build_from_library(lib, index_db, progress=True, rebuild=True)
    print("search index:", result, index_db, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
