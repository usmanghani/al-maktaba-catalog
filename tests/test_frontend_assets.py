"""Static checks for the frontend PWA slice (no browser or network needed)."""

import json
import re
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"


def read_text(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


class FrontendAssetsTest(unittest.TestCase):
    def test_required_files_exist(self):
        for name in (
            "index.html",
            "app.js",
            "style.css",
            "manifest.webmanifest",
            "sw.js",
            "offline.html",
            "icon.svg",
        ):
            with self.subTest(name=name):
                path = STATIC / name
                self.assertTrue(path.is_file(), f"missing {path}")
                self.assertGreater(path.stat().st_size, 0)

    def test_manifest_is_valid_and_references_icons(self):
        manifest = json.loads(read_text("manifest.webmanifest"))
        self.assertEqual(manifest["name"], "Al-Maktaba al-Basiqa")
        self.assertEqual(manifest["short_name"], "Maktaba")
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["display"], "standalone")
        self.assertIn("theme_color", manifest)
        self.assertIn("background_color", manifest)
        self.assertTrue(re.match(r"^#[0-9a-fA-F]{6}$", manifest["theme_color"]))
        self.assertTrue(re.match(r"^#[0-9a-fA-F]{6}$", manifest["background_color"]))
        icons = manifest.get("icons")
        self.assertIsInstance(icons, list)
        self.assertTrue(icons)
        icon_srcs = [icon.get("src", "") for icon in icons]
        self.assertTrue(any(src.endswith("icon.svg") for src in icon_srcs), icon_srcs)
        for icon in icons:
            self.assertIn("type", icon)
            self.assertIn("sizes", icon)
            src = icon["src"]
            if src.startswith("/static/"):
                self.assertTrue((STATIC / src[len("/static/"):]).is_file(), src)

    def test_index_preserves_existing_ui_and_adds_pwa_hooks(self):
        html = read_text("index.html")
        existing_ids = [
            "brandTitle", "brandSub", "languageTabs", "searchInput", "searchMode",
            "sortSelect", "fannFilter", "maslakFilter", "centuryFilter", "sourceFilter",
            "sectionFilter", "readableOnly", "clearFilters", "summary", "results",
            "pagination", "attribution", "updated", "modalBackdrop", "modalBody",
            "modalClose", "readerBackdrop", "readerTitle", "readerAuthor", "readerPrev",
            "readerNext", "readerPageInfo", "readerFontDown", "readerFontUp",
            "readerSearchForm", "readerSearchInput", "readerSearchResults",
            "readerContent", "readerSource", "readerPageBottom",
        ]
        for element_id in existing_ids:
            with self.subTest(existing=element_id):
                self.assertRegex(html, rf'id="{re.escape(element_id)}"')

        new_ids = [
            "installBtn", "profileSection", "profileBadge", "profileStatus",
            "profileVoice", "genderMale", "genderFemale", "dailySection",
            "dailyContent", "dailyDate", "dailyFeedLink", "dailyListenBtn",
            "dailyAudio", "dailyAudioStatus", "podcastSection", "podcastFeedLink",
            "podcastPlayer", "podcastNow", "podcastEpisodes", "readerListen",
            "readerAudioWrap", "readerAudio", "readerAudioStatus", "readerCopyNote",
        ]
        for element_id in new_ids:
            with self.subTest(new=element_id):
                self.assertRegex(html, rf'id="{re.escape(element_id)}"')

        self.assertIn('rel="manifest" href="/manifest.webmanifest"', html)
        self.assertIn('name="theme-color"', html)
        self.assertIn('name="apple-mobile-web-app-capable"', html)
        self.assertIn('rel="apple-touch-icon"', html)
        self.assertIn('src="/static/app.js"', html)
        self.assertRegex(html, r'id="genderMale"[^>]*data-gender="male"')
        self.assertRegex(html, r'id="genderFemale"[^>]*data-gender="female"')
        self.assertIn('aria-pressed="true"', html)
        self.assertNotRegex(html, r'<script[^>]+src=["\']https?://')
        self.assertNotRegex(html, r'<link[^>]+href=["\']https?://')

    def test_app_js_wires_contract_endpoints_and_features(self):
        js = read_text("app.js")
        expected_endpoints = [
            "/api/stats", "/api/filters", "/api/books", "/api/book", "/api/author",
            "/api/library", "/api/library/search", "/api/reader", "/api/reader/search",
            "/api/page-image", "/api/profile", "/api/daily", "/api/tts",
            "/api/podcast/episodes", "/feed/", "/audio/daily/", "/sw.js",
        ]
        for endpoint in expected_endpoints:
            with self.subTest(endpoint=endpoint):
                self.assertIn(endpoint, js)

        for hook in (
            "serviceWorker", "beforeinstallprompt", "appinstalled",
            "postJson", "credentials", "AbortController",
        ):
            with self.subTest(hook=hook):
                self.assertIn(hook, js)

        self.assertRegex(js, r'method:\s*"POST"')
        self.assertRegex(js, r'postJson\("/api/profile"')
        self.assertRegex(js, r'api\("/api/daily"')
        self.assertRegex(js, r'api\("/api/podcast/episodes"')
        self.assertRegex(js, r'new URL\("/api/tts"')
        self.assertIn("maktaba_gender", js)
        self.assertIn("chooseGender", js)
        self.assertIn("effectiveGenderFor", js)
        self.assertIn("gender: effective", js)
        self.assertIn("book_id: data.book.book_id", js)
        self.assertIn("book_id: r.bookId, page: r.page", js)
        # Profile POST sends gender + language JSON.
        self.assertRegex(js, r'payload\s*=\s*\{\s*gender[^}]*language')
        # Own-copy modal UX, with no book-request endpoint anywhere in the frontend.
        self.assertIn("Read online — our archived copy", js)
        self.assertIn("Archived copy", js)
        self.assertIn("Original source links", js)
        self.assertIn("Open original source", js)
        self.assertIn("Not in our archive yet", js)
        self.assertIn("Reading archived copy", js)
        self.assertIn("library_only", js)
        self.assertNotIn("request-book", js)
        self.assertNotIn("Request our copy", js)
        self.assertNotRegex(js, r'https?://')

    def test_library_tab_uses_paginated_load_more(self):
        js = read_text("app.js")
        self.assertIn("LIBRARY_PAGE_SIZE = 200", js)
        self.assertRegex(
            js,
            r'api\("/api/library",\s*\{\s*lang:\s*state\.lang,\s*limit:\s*LIBRARY_PAGE_SIZE,\s*offset\s*\}\)',
        )
        self.assertIn("loadMoreLibraryBooks", js)
        self.assertIn('"Load more"', js)
        self.assertIn("total_in_language", js)
        self.assertIn("Load more", js)
        self.assertRegex(js, r'All "\s*\+\s*lib\.loaded\.toLocaleString\(\)\s*\+\s*" readable book\(s\) loaded')
        self.assertGreaterEqual(len(re.findall(r"resetLibraryState\(\);", js)), 5)
        self.assertIn("openReader(item.lang, item.book_id)", js)

    def test_service_worker_handles_cache_and_offline(self):
        sw = read_text("sw.js")
        self.assertRegex(sw, r'addEventListener\(["\']install["\']')
        self.assertRegex(sw, r'addEventListener\(["\']activate["\']')
        self.assertRegex(sw, r'addEventListener\(["\']fetch["\']')
        self.assertIn("caches.open", sw)
        self.assertIn("cache.add", sw)
        self.assertIn("cache.match", sw)
        self.assertIn("skipWaiting", sw)
        self.assertIn("clients.claim", sw)
        self.assertIn('request.mode === "navigate"', sw)
        self.assertIn("/api/", sw)
        self.assertIn("offline.html", sw)
        self.assertIn("/static/app.js", sw)
        self.assertIn("/static/style.css", sw)
        self.assertIn("/manifest.webmanifest", sw)
        self.assertNotRegex(sw, r'https?://')

    def test_offline_page_is_self_contained(self):
        html = read_text("offline.html")
        self.assertIn("You're offline", html)
        self.assertIn("window.location.reload()", html)
        self.assertIn('href="/"', html)
        self.assertIn('name="viewport"', html)
        self.assertNotRegex(html, r'<script[^>]+src=["\']https?://')
        self.assertNotRegex(html, r'<link[^>]+href=["\']https?://')

    def test_icon_is_valid_svg(self):
        svg = read_text("icon.svg")
        root = ET.fromstring(svg)
        self.assertTrue(root.tag.endswith("svg"))
        self.assertIn("viewBox", root.attrib)
        self.assertNotIn("<image", svg.lower())
        self.assertNotIn("xlink:href", svg)

    def test_style_has_responsive_new_sections(self):
        css = read_text("style.css")
        for selector in (".home-grid", ".panel", ".profile-controls", ".segmented",
                         ".daily-text", ".audio-bar", ".episodes", ".episode-play",
                         ".reader-audio-wrap", ".source-links", ".reader-copy-note"):
            with self.subTest(selector=selector):
                self.assertIn(selector, css)
        self.assertIn("@media (max-width: 640px)", css)
        self.assertIn("@media (min-width: 960px)", css)
        self.assertNotRegex(css, r'https?://')
        self.assertNotIn("@import", css)


if __name__ == "__main__":
    unittest.main()
