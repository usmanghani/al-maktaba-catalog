"""Tests for TTS voices, daily reading, episodes, RSS, and the podcast CLI."""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ingest_library import init_library_db  # noqa: E402
from maktaba import podcast, tts  # noqa: E402
from maktaba.library import Library  # noqa: E402


def make_library(tmp: Path, books, pages, name="library.sqlite") -> Library:
    """Create a temporary library.sqlite and return a Library view on it."""
    db_path = tmp / name
    con = init_library_db(db_path)
    try:
        for book in books:
            row = {
                "lang": book.get("lang", "ur"),
                "book_id": book["book_id"],
                "title": book.get("title", "Untitled"),
                "author": book.get("author", ""),
                "fann": book.get("fann", ""),
                "maslak": "",
                "century": None,
                "s3_prefix": f"s3/{book['book_id']}",
                "original_key": f"{book['book_id']}.pdf",
                "original_size": 1,
                "original_sha256": "0" * 64,
                "text_key": f"{book['book_id']}.txt",
                "text_chars": book.get("text_chars", 100),
                "page_count": book.get("page_count", 1),
                "content_source": "ocr",
                "source": book.get("source", "archive"),
                "source_page": "",
                "source_pdf": "",
                "ingested_at": book.get("ingested_at", "2026-01-01T00:00:00Z"),
            }
            con.execute(
                "INSERT INTO library (lang, book_id, title, author, fann, maslak, century, s3_prefix, "
                "original_key, original_size, original_sha256, text_key, text_chars, page_count, "
                "content_source, source, source_page, source_pdf, ingested_at) "
                "VALUES (:lang, :book_id, :title, :author, :fann, :maslak, :century, :s3_prefix, "
                ":original_key, :original_size, :original_sha256, :text_key, :text_chars, :page_count, "
                ":content_source, :source, :source_page, :source_pdf, :ingested_at)",
                row,
            )
        for page in pages:
            con.execute(
                "INSERT INTO library_pages (lang, book_id, page_no, text) VALUES (?, ?, ?, ?)",
                (
                    page.get("lang", "ur"),
                    page["book_id"],
                    page["page_no"],
                    page["text"],
                ),
            )
        con.commit()
    finally:
        con.close()
    return Library(str(db_path))


class FakeCatalog:
    def __init__(self, books):
        self.books = books

    def search(self, lang="ur", q=None, **kwargs):
        return {"lang": lang, "total": len(self.books), "books": list(self.books)}


class VoiceCatalogTests(unittest.TestCase):
    def test_catalog_covers_contract_voices(self):
        expected = {
            ("ur", "male"): "ur-PK-AsadNeural",
            ("ur", "female"): "ur-PK-UzmaNeural",
            ("ar", "male"): "ar-SA-HamedNeural",
            ("ar", "female"): "ar-SA-ZariyahNeural",
            ("en", "male"): "en-US-GuyNeural",
            ("en", "female"): "en-US-AriaNeural",
            ("hi", "male"): "hi-IN-MadhurNeural",
            ("hi", "female"): "hi-IN-SwaraNeural",
        }
        for (lang, gender), voice in expected.items():
            self.assertEqual(tts.VOICE_CATALOG[lang][gender], voice)
            self.assertEqual(
                tts.resolve_voice(lang, gender),
                {"voice": voice, "gender": gender, "lang": lang},
            )

    def test_normalize_gender(self):
        self.assertEqual(tts.normalize_gender("Male"), "male")
        self.assertEqual(tts.normalize_gender("  female "), "female")
        for bad in (None, "", "other", "m", 1):
            with self.assertRaises(ValueError):
                tts.normalize_gender(bad)

    def test_effective_gender_precedence(self):
        self.assertEqual(tts.effective_gender("female", "male"), "female")
        self.assertEqual(tts.effective_gender("male", "female"), "male")
        self.assertEqual(tts.effective_gender(None, "female"), "female")
        self.assertEqual(tts.effective_gender("bogus", "female"), "female")
        self.assertEqual(tts.effective_gender("bogus", "also-bogus"), "male")
        self.assertEqual(tts.effective_gender(None, None), "male")
        self.assertEqual(tts.effective_gender("FEMALE", "male"), "female")

    def test_resolve_voice_rejects_unknown_language_and_gender(self):
        with self.assertRaises(ValueError):
            tts.resolve_voice("xx", "male")
        with self.assertRaises(ValueError):
            tts.resolve_voice("ur", "robot")

    def test_synthesize_uses_edge_tts_lazily(self):
        calls = {}

        class FakeCommunicate:
            def __init__(self, text, voice, rate="+0%"):
                calls["init"] = {"text": text, "voice": voice, "rate": rate}

            async def save(self, out):
                calls["save"] = out
                Path(out).write_bytes(b"ID3" + b"\x00" * 97)

        fake_module = types.ModuleType("edge_tts")
        fake_module.Communicate = FakeCommunicate
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "nested" / "dir" / "clip.mp3"
            with mock.patch.dict(sys.modules, {"edge_tts": fake_module}):
                result = tts.synthesize("  السلام علیکم  ", "ur", "FEMALE", str(out), rate="-5%")
            self.assertEqual(calls["init"], {"text": "السلام علیکم", "voice": "ur-PK-UzmaNeural", "rate": "-5%"})
            self.assertEqual(calls["save"], str(out))
            self.assertEqual(
                result,
                {
                    "path": str(out),
                    "voice": "ur-PK-UzmaNeural",
                    "gender": "female",
                    "lang": "ur",
                    "chars": len("السلام علیکم"),
                    "bytes": 100,
                },
            )

    def test_synthesize_failure_raises_runtime_error(self):
        class FailingCommunicate:
            def __init__(self, *args, **kwargs):
                pass

            async def save(self, out):
                Path(out).write_bytes(b"partial")
                raise ConnectionError("network down")

        fake_module = types.ModuleType("edge_tts")
        fake_module.Communicate = FailingCommunicate
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "fail.mp3"
            with mock.patch.dict(sys.modules, {"edge_tts": fake_module}):
                with self.assertRaises(RuntimeError):
                    tts.synthesize("hello", "en", "male", str(out))
            self.assertFalse(out.exists())

    def test_synthesize_rejects_empty_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                tts.synthesize("   ", "en", "male", str(Path(tmp) / "x.mp3"))


class DailyReadingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.books = [
            {"book_id": "b1", "title": "کتاب ایک", "author": "مصنف اول", "fann": "fiqh", "source": "archive", "page_count": 3},
            {"book_id": "b2", "title": "کتاب دو", "author": "مصنف دوم", "fann": "hadith", "source": "idara", "page_count": 2},
        ]
        self.pages = []
        for b in self.books:
            for p in range(1, b["page_count"] + 1):
                self.pages.append(
                    {"book_id": b["book_id"], "page_no": p, "text": f"متن {b['book_id']} صفحہ {p} کا مواد"}
                )
        self.library = make_library(self.root, self.books, self.pages)
        self.catalog = FakeCatalog(
            [
                {"lang": "ur", "book_id": "c1", "title": "کیٹلاگ کتاب", "author": "مصنف", "fann": "adab", "source": "telegram"}
            ]
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_daily_reading_is_deterministic_and_points_at_real_page(self):
        first = podcast.daily_reading(self.catalog, self.library, "2026-12-21", "ur")
        second = podcast.daily_reading(self.catalog, self.library, "2026-12-21", "ur")
        self.assertEqual(first, second)
        self.assertEqual(first["date"], "2026-12-21")
        self.assertEqual(first["lang"], "ur")
        book = first["book"]
        self.assertEqual(set(book), {"lang", "book_id", "title", "author", "fann", "source"})
        self.assertIn(book["book_id"], {"b1", "b2"})
        book_row = next(b for b in self.books if b["book_id"] == book["book_id"])
        self.assertEqual(book["title"], book_row["title"])
        self.assertGreaterEqual(first["page"], 1)
        self.assertLessEqual(first["page"], book_row["page_count"])
        self.assertGreaterEqual(first["page_end"], first["page"])
        self.assertGreaterEqual(first["pages_read"], 1)
        self.assertTrue(first.get("audiobook_excerpt"))
        self.assertTrue(first.get("word_count", 0) > 0)
        self.assertIn(f"متن {book['book_id']} صفحہ {first['page']} کا مواد", first["text"])
        self.assertNotIn("صفحہ: " + str(first["page"]), first["text"])
        self.assertIn(book["title"], first["attribution"])

    def test_daily_reading_changes_with_date_and_is_seeded(self):
        results = [podcast.daily_reading(self.catalog, self.library, f"2026-12-{day:02d}", "ur") for day in range(1, 15)]
        self.assertTrue(all(r["text"] for r in results))
        combos = {(r["book"]["book_id"], r["page"]) for r in results}
        self.assertGreater(len(combos), 1)
        # Recompute a specific date and confirm stability.
        self.assertEqual(podcast.daily_reading(self.catalog, self.library, "2026-12-05", "ur"), results[4])

    def test_daily_reading_falls_back_to_catalog(self):
        empty_library = Library(str(self.root / "missing.sqlite"))
        reading = podcast.daily_reading(self.catalog, empty_library, "2026-12-21", "ur")
        self.assertEqual(reading["book"]["book_id"], "c1")
        self.assertEqual(reading["book"]["title"], "کیٹلاگ کتاب")
        self.assertEqual(reading["book"]["source"], "telegram")
        self.assertEqual(reading["text"], "")
        self.assertEqual(reading["page"], 0)
        self.assertIn("کیٹلاگ کتاب", reading["attribution"])

    def test_daily_reading_with_no_books_returns_none(self):
        reading = podcast.daily_reading(FakeCatalog([]), Library(str(self.root / "missing.sqlite")), "2026-12-21", "en")
        self.assertIsNone(reading["book"])
        self.assertEqual(reading["text"], "")
        self.assertEqual(reading["page"], 0)

    def test_daily_reading_skips_empty_pages(self):
        extra = make_library(
            self.root,
            [{"book_id": "empty1", "title": "Empty", "page_count": 3, "text_chars": 50}],
            [
                {"book_id": "empty1", "page_no": 1, "text": ""},
                {"book_id": "empty1", "page_no": 2, "text": "  "},
                {"book_id": "empty1", "page_no": 3, "text": "یہ موجود متن اس کتاب میں ہے"},
            ],
            name="empty.sqlite",
        )
        for day in range(1, 10):
            reading = podcast.daily_reading(self.catalog, extra, f"2026-12-{day:02d}", "ur")
            self.assertEqual(reading["book"]["book_id"], "empty1")
            self.assertEqual(reading["page"], 3)
            self.assertEqual(reading["text"], "یہ موجود متن اس کتاب میں ہے")

    def test_daily_reading_validates_date_and_lang(self):
        with self.assertRaises(ValueError):
            podcast.daily_reading(self.catalog, self.library, "2026/12/21", "ur")
        with self.assertRaises(ValueError):
            podcast.daily_reading(self.catalog, self.library, "2026-13-01", "ur")
        with self.assertRaises(ValueError):
            podcast.daily_reading(self.catalog, self.library, "2026-12-21", "xx")


class EpisodeAndRssTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.base_dir = self.root / "audio"
        self.books = [
            {
                "book_id": "b1",
                "title": "Kitab & <Ahadith>",
                "author": "Author > One",
                "fann": "hadith",
                "source": "archive",
                "page_count": 2,
            }
        ]
        self.pages = [
            {"book_id": "b1", "page_no": 1, "text": "یہ پہلا صفحہ کا متن ہے۔"},
            {"book_id": "b1", "page_no": 2, "text": "یہ دوسرا صفحہ کا متن ہے۔"},
        ]
        self.library = make_library(self.root, self.books, self.pages)
        self.catalog = FakeCatalog([])

    def tearDown(self):
        self.tmp.cleanup()

    def fake_synth(self, text, lang, gender, out_path, rate="+0%"):
        voice = tts.resolve_voice(lang, gender)["voice"]
        data = (lang + gender + text).encode("utf-8")[:64]
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(data)
        return {
            "path": str(out_path),
            "voice": voice,
            "gender": gender,
            "lang": lang,
            "chars": len(text),
            "bytes": len(data),
        }

    def test_episode_path_layout_and_validation(self):
        path = podcast.episode_path("ur", "female", "2026-12-21", str(self.base_dir))
        self.assertEqual(path, self.base_dir / "daily" / "ur" / "female" / "2026-12-21.mp3")
        with self.assertRaises(ValueError):
            podcast.episode_path("xx", "male", "2026-12-21", str(self.base_dir))
        with self.assertRaises(ValueError):
            podcast.episode_path("ur", "robot", "2026-12-21", str(self.base_dir))
        with self.assertRaises(ValueError):
            podcast.episode_path("ur", "male", "21-12-2026", str(self.base_dir))
        default_path = podcast.episode_path("en", "male", None, str(self.base_dir))
        self.assertRegex(default_path.name, r"^\d{4}-\d{2}-\d{2}\.mp3$")

    def test_generate_episode_writes_mp3_metadata_and_lists_sorted(self):
        captured = []

        def synth(text, lang, gender, out_path, rate="+0%"):
            captured.append({"text": text, "lang": lang, "gender": gender, "out_path": out_path})
            return self.fake_synth(text, lang, gender, out_path, rate)

        with mock.patch("maktaba.tts.synthesize", side_effect=synth):
            meta = podcast.generate_daily_episode(
                self.catalog,
                self.library,
                "ur",
                "female",
                base_dir=str(self.base_dir),
                date_str="2026-12-21",
                base_url="https://public.example/",
            )
            older = podcast.generate_daily_episode(
                self.catalog,
                self.library,
                "ur",
                "female",
                base_dir=str(self.base_dir),
                date_str="2026-12-20",
                base_url="https://public.example",
            )

        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0]["lang"], "ur")
        self.assertEqual(captured[0]["gender"], "female")
        self.assertEqual(captured[0]["out_path"], str(self.base_dir / "daily" / "ur" / "female" / "2026-12-21.mp3"))
        script = captured[0]["text"]
        self.assertIn("Kitab & <Ahadith>", script)
        self.assertTrue("یہ پہلا صفحہ کا متن ہے۔" in script or "یہ دوسرا صفحہ کا متن ہے۔" in script)
        self.assertGreaterEqual(captured[0]["text"].count("\n\n"), 3)
        self.assertNotIn("Page 1", script)

        expected_keys = {
            "date", "lang", "gender", "voice", "title", "book_id", "page",
            "audio_file", "audio_url", "feed_url", "chars",
        }
        self.assertTrue(expected_keys.issubset(meta.keys()))
        self.assertEqual(meta["date"], "2026-12-21")
        self.assertEqual(meta["lang"], "ur")
        self.assertEqual(meta["gender"], "female")
        self.assertEqual(meta["voice"], "ur-PK-UzmaNeural")
        self.assertEqual(meta["title"], "Kitab & <Ahadith>")
        self.assertEqual(meta["book_id"], "b1")
        self.assertIn(meta["page"], (1, 2))
        self.assertEqual(meta["kind"], "audiobook_excerpt")
        self.assertGreaterEqual(meta["pages_read"], 1)
        self.assertIn("page_end", meta)
        self.assertIn("text", meta)
        self.assertIn("book", meta)
        self.assertTrue(meta["text"])
        self.assertEqual(meta["audio_file"], str(self.base_dir / "daily" / "ur" / "female" / "2026-12-21.mp3"))
        self.assertTrue(Path(meta["audio_file"]).exists())
        self.assertEqual(
            meta["audio_url"],
            "https://public.example/audio/daily/ur/female/2026-12-21.mp3",
        )
        self.assertEqual(meta["feed_url"], "https://public.example/feed/ur/female.xml")
        self.assertGreater(meta["chars"], 0)
        meta_json = Path(meta["audio_file"]).with_suffix(".json")
        self.assertTrue(meta_json.exists())
        self.assertEqual(json.loads(meta_json.read_text(encoding="utf-8")), meta)
        self.assertEqual(older["audio_url"], "https://public.example/audio/daily/ur/female/2026-12-20.mp3")

        episodes = podcast.list_episodes("ur", "female", str(self.base_dir))
        self.assertEqual([e["date"] for e in episodes], ["2026-12-21", "2026-12-20"])
        self.assertNotIn("text", episodes[0])
        self.assertEqual(podcast.list_episodes("en", "male", str(self.base_dir)), [])

        # Corrupt/malformed metadata files are ignored.
        (self.base_dir / "daily" / "ur" / "female" / "bad.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(len(podcast.list_episodes("ur", "female", str(self.base_dir))), 2)

    def test_generate_episode_handles_empty_library_text(self):
        with mock.patch("maktaba.tts.synthesize", side_effect=self.fake_synth) as synth:
            meta = podcast.generate_daily_episode(
                FakeCatalog([{"lang": "en", "book_id": "c1", "title": "Catalog Book", "author": "", "fann": "", "source": "archive"}]),
                Library(str(self.root / "missing.sqlite")),
                "en",
                "male",
                base_dir=str(self.base_dir),
                date_str="2026-12-21",
            )
        self.assertEqual(meta["book_id"], "c1")
        self.assertEqual(meta["voice"], "en-US-GuyNeural")
        script = synth.call_args.args[0]
        self.assertIn("Catalog Book", script)
        self.assertIn("No reading text is available", script)
        self.assertEqual(meta["audio_url"], "/audio/daily/en/male/2026-12-21.mp3")
        self.assertEqual(meta["feed_url"], "/feed/en/male.xml")

    def test_render_rss_valid_xml_escaping_and_enclosures(self):
        with mock.patch("maktaba.tts.synthesize", side_effect=self.fake_synth):
            for date in ("2026-12-20", "2026-12-21"):
                podcast.generate_daily_episode(
                    self.catalog,
                    self.library,
                    "ur",
                    "female",
                    base_dir=str(self.base_dir),
                    date_str=date,
                    base_url="https://feed.example",
                )
        xml_text = podcast.render_rss(
            "ur",
            "female",
            base_dir=str(self.base_dir),
            base_url="https://feed.example/",
            title="Feed & <Title>",
        )
        self.assertTrue(xml_text.startswith('<?xml version="1.0" encoding="UTF-8"?>'))
        root = ET.fromstring(xml_text)
        self.assertEqual(root.tag, "rss")
        self.assertEqual(root.attrib.get("version"), "2.0")
        channel = root.find("channel")
        self.assertIsNotNone(channel)
        self.assertEqual(channel.findtext("title"), "Feed & <Title>")
        self.assertEqual(channel.findtext("link"), "https://feed.example/feed/ur/female.xml")
        items = channel.findall("item")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].findtext("pubDate"), "Mon, 21 Dec 2026 00:00:00 GMT")
        self.assertEqual(items[1].findtext("pubDate"), "Sun, 20 Dec 2026 00:00:00 GMT")
        for item in items:
            enclosure = item.find("enclosure")
            self.assertIsNotNone(enclosure)
            url = enclosure.attrib["url"]
            self.assertTrue(url.startswith("https://feed.example/audio/daily/ur/female/"))
            self.assertEqual(enclosure.attrib["type"], "audio/mpeg")
            date = url.rsplit("/", 1)[-1].removesuffix(".mp3")
            mp3 = self.base_dir / "daily" / "ur" / "female" / f"{date}.mp3"
            self.assertTrue(mp3.exists())
            self.assertEqual(int(enclosure.attrib["length"]), mp3.stat().st_size)
            self.assertEqual(item.findtext("guid"), url)
        # Title with XML special characters is escaped in the output and parses back intact.
        self.assertIn("Kitab &amp; &lt;Ahadith&gt;", xml_text)
        self.assertEqual(items[0].findtext("title"), "Kitab & <Ahadith>")

    def test_render_rss_empty_feed_and_validation(self):
        xml_text = podcast.render_rss("ar", "male", base_dir=str(self.base_dir), base_url="")
        root = ET.fromstring(xml_text)
        self.assertEqual(root.find("channel").findall("item"), [])
        with self.assertRaises(ValueError):
            podcast.render_rss("xx", "male", base_dir=str(self.base_dir))
        with self.assertRaises(ValueError):
            podcast.render_rss("ur", "other", base_dir=str(self.base_dir))

    def test_render_rss_xml_escapes_generated_metadata(self):
        directory = self.base_dir / "daily" / "en" / "male"
        directory.mkdir(parents=True)
        date = "2026-12-21"
        (directory / f"{date}.mp3").write_bytes(b"abc")
        (directory / f"{date}.json").write_text(
            json.dumps(
                {
                    "date": date,
                    "lang": "en",
                    "gender": "male",
                    "title": "A & B <C>",
                    "book_id": "b1",
                    "page": 1,
                    "audio_url": "/audio/daily/en/male/2026-12-21.mp3",
                    "feed_url": "/feed/en/male.xml",
                    "chars": 10,
                }
            ),
            encoding="utf-8",
        )
        xml_text = podcast.render_rss("en", "male", base_dir=str(self.base_dir))
        self.assertIn("A &amp; B &lt;C&gt;", xml_text)
        root = ET.fromstring(xml_text)
        self.assertEqual(root.find("channel/item/title").text, "A & B <C>")


class CliTests(unittest.TestCase):
    def test_cli_help(self):
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "generate_podcast.py"), "--help"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=30,
            cwd=str(REPO_ROOT),
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for flag in ("--lang", "--gender", "--all", "--date", "--base-dir", "--base-url", "--catalog", "--library", "--skip-if-exists"):
            self.assertIn(flag, proc.stdout)

    def test_cli_generates_with_mocked_tts(self):
        import generate_podcast

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = make_library(
                root,
                [{"book_id": "b1", "title": "Title One", "author": "Author", "page_count": 1}],
                [{"book_id": "b1", "page_no": 1, "text": "یہ ایک کتاب کا متن ہے۔"}],
            )
            catalog_db = root / "catalog.sqlite"
            con = sqlite3.connect(str(catalog_db))
            con.execute("CREATE TABLE languages (lang TEXT PRIMARY KEY, label TEXT, sort_order INTEGER, meta_json TEXT)")
            con.execute(
                "CREATE TABLE books (id INTEGER PRIMARY KEY, uid TEXT, lang TEXT, book_id TEXT, title TEXT, author TEXT, "
                "fann TEXT, maslak TEXT, century INTEGER, work_key TEXT, downloads INTEGER, year TEXT, source TEXT, "
                "alt_title TEXT, source_label TEXT, channel_title TEXT, size TEXT, page TEXT, pdf TEXT, cover TEXT, reader TEXT)"
            )
            con.execute("CREATE VIRTUAL TABLE books_fts USING fts5(title, author, content='books', content_rowid='id')")
            con.execute("CREATE TABLE sections (uid TEXT, section TEXT)")
            con.commit()
            con.close()

            def synth(text, lang, gender, out_path, rate="+0%"):
                Path(out_path).write_bytes(b"mp3bytes")
                return {"path": str(out_path), "voice": tts.resolve_voice(lang, gender)["voice"], "gender": gender, "lang": lang, "chars": len(text), "bytes": 8}

            argv = [
                "--lang", "ur",
                "--gender", "female",
                "--date", "2026-12-21",
                "--base-dir", str(root / "audio"),
                "--catalog", str(catalog_db),
                "--library", str(library.db_path),
            ]
            out = io.StringIO()
            with mock.patch("maktaba.tts.synthesize", side_effect=synth), contextlib.redirect_stdout(out):
                rc = generate_podcast.main(argv)
            self.assertEqual(rc, 0)
            payload = json.loads(out.getvalue().strip().splitlines()[0])
            self.assertEqual(payload["lang"], "ur")
            self.assertEqual(payload["gender"], "female")
            self.assertTrue(Path(payload["audio_file"]).exists())

            # --skip-if-exists skips the already generated episode.
            out2 = io.StringIO()
            with mock.patch("maktaba.tts.synthesize", side_effect=AssertionError("should not synthesize")), contextlib.redirect_stdout(out2):
                rc2 = generate_podcast.main(argv + ["--skip-if-exists"])
            self.assertEqual(rc2, 0)
            self.assertTrue(json.loads(out2.getvalue().strip())["skipped"])


if __name__ == "__main__":
    unittest.main()
