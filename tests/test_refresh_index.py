"""Tests for daily index validation/build refresh."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import refresh_index


def write_lang_fixture(data_dir: Path, lang: str, count: int = 1, *, updated: str = "2026-12-21") -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    meta_path = data_dir / "meta.json"
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        meta = {"updated": updated, "languages": {}}
    meta["updated"] = updated
    meta["languages"][lang] = {"label": lang, "count": count, "group_count": count}
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    books = []
    for i in range(count):
        bid = f"book-{lang}-{i}"
        books.append([
            bid, f"Title {lang} {i}", "Author", "fiqh", "ahlesunnat", 10,
            f"work {lang} {i}", 100 - i, "2020", "archive", "", "",
        ])
    (data_dir / f"books-{lang}.json").write_text(json.dumps(books, ensure_ascii=False), encoding="utf-8")
    (data_dir / f"books-{lang}-top.json").write_text(json.dumps(books, ensure_ascii=False), encoding="utf-8")
    (data_dir / f"sections-{lang}.json").write_text(
        json.dumps({"darsiyat": [], "makhtutat": [], "taaruf": []}), encoding="utf-8"
    )


class RefreshIndexTests(unittest.TestCase):
    def test_validate_data_dir_and_build_catalog(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            data = repo / "site" / "data"
            write_lang_fixture(data, "ur", 2)
            catalog = root / "catalog.sqlite"
            result = refresh_index.refresh_index(
                repo_dir=repo, data_dir=data, catalog_out=catalog,
                skip_harvest=True, skip_s3=True, min_file_bytes=1,
            )
            self.assertTrue(result["ok"])
            self.assertEqual(result["records"], 2)
            self.assertEqual(result["built"]["total_books"], 2)
            self.assertTrue(catalog.is_file())
            con = sqlite3.connect(catalog)
            try:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM books").fetchone()[0], 2)
            finally:
                con.close()

    def test_missing_or_tiny_harvest_file_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            data = Path(td)
            write_lang_fixture(data, "ur", 1)
            (data / "books-ur.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                refresh_index.validate_data_dir(data, min_file_bytes=10)
            (data / "books-ur.json").unlink()
            with self.assertRaises(RuntimeError):
                refresh_index.validate_data_dir(data, min_file_bytes=1)

    def test_shrink_guard_preserves_existing_catalog(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            catalog = root / "catalog.sqlite"
            con = sqlite3.connect(catalog)
            con.execute("CREATE TABLE books (lang TEXT)")
            con.executemany("INSERT INTO books VALUES (?)", [("ur",)] * 10)
            con.commit(); con.close()
            before_bytes = catalog.read_bytes()
            repo = root / "repo"
            data = repo / "site" / "data"
            write_lang_fixture(data, "ur", 1)
            with self.assertRaises(RuntimeError):
                refresh_index.refresh_index(
                    repo_dir=repo, data_dir=data, catalog_out=catalog,
                    skip_harvest=True, skip_s3=True, min_file_bytes=1, min_shrink=0.8,
                )
            self.assertEqual(catalog.read_bytes(), before_bytes)

    def test_validate_no_shrink(self):
        refresh_index.validate_no_shrink({"ur": 100}, {"ur": 80}, 0.8)
        with self.assertRaises(RuntimeError):
            refresh_index.validate_no_shrink({"ur": 100}, {"ur": 79}, 0.8)
        with self.assertRaises(RuntimeError):
            refresh_index.validate_no_shrink({"ur": 100, "ar": 100}, {"ur": 100, "ar": 10}, 0.8)


if __name__ == "__main__":
    unittest.main()
