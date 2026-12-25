"""Tests for MCP server extensions, discovery CLI, and plugin/OpenAPI manifests.

No network or real database is used: catalog/library/search are fakes and
urllib.request.urlopen is replaced with an in-memory JSON-RPC responder.
"""

from __future__ import annotations

import io
import json
import re
import sys
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from mcp import discover as discover_mod  # noqa: E402
from mcp import server as server_mod  # noqa: E402


class FakeCatalog:
    def search(self, **kwargs):
        return {"total": 1, "books": [{"book_id": "namaz-ki-ahmiyat", "title": "نماز کی اہمیت"}], "query": kwargs}

    def get_book(self, lang, book_id):
        if book_id == "namaz-ki-ahmiyat":
            return {"lang": lang, "book_id": book_id, "title": "نماز کی اہمیت"}
        return None

    def stats(self):
        return {"total_books": 9, "updated": "2026-12-21"}

    def filters(self, lang="ur"):
        return {"lang": lang, "fann": {"fiqh": 2}}

    def authors(self, lang="ur", q=None, limit=50):
        return [{"author": "امام احمد رضا خان", "count": 2}]

    def get_author(self, name, lang="ur", limit=100, offset=0):
        if name != "امام احمد رضا خان":
            return None
        return {"author": name, "lang": lang, "total": 2}


class FakeLibrary:
    available = True

    def __init__(self):
        self.books = {
            ("ur", "quran-urdu"): {
                "lang": "ur",
                "book_id": "quran-urdu",
                "title": "قرآن حکیم اردو ترجمہ",
                "author": "مترجم",
                "fann": "quran",
                "maslak": "",
                "century": None,
                "source": "archive",
                "page_count": 2,
            },
            ("ar", "fiqh-ar"): {
                "lang": "ar",
                "book_id": "fiqh-ar",
                "title": "کتاب الفقه",
                "author": "فقیه",
                "fann": "fiqh",
                "maslak": "",
                "century": 5,
                "source": "archive",
                "page_count": 1,
            },
        }
        self.pages = {
            ("ur", "quran-urdu", 1): "پہلا صفحہ کا متن",
            ("ur", "quran-urdu", 2): "دوسرا صفحہ کا متن",
            ("ar", "fiqh-ar", 1): "نص الفقه",
        }

    def count(self):
        return len(self.books)

    def keys(self, lang):
        return {bid for (code, bid) in self.books if code == lang}

    def list_books(self, lang=None, limit=100):
        books = [dict(v) for (code, _), v in self.books.items() if not lang or code == lang]
        return books[:limit]

    def get_book(self, lang, book_id):
        book = self.books.get((lang, book_id))
        return dict(book) if book else None

    def get_page(self, lang, book_id, page=1):
        book = self.get_book(lang, book_id)
        if not book:
            return None
        page_count = int(book.get("page_count") or 0)
        page = int(page)
        if page < 1 or page > page_count:
            raise ValueError(f"page must be between 1 and {page_count}")
        return {
            "book": book,
            "page": page,
            "page_count": page_count,
            "text": self.pages.get((lang, book_id, page), ""),
            "has_prev": page > 1,
            "has_next": page < page_count,
            "image_available": False,
            "image_key": None,
        }


class FakeSearch:
    def search_books(self, q, lang=None, limit=20):
        return [
            {
                "lang": lang or "ur",
                "book_id": "quran-urdu",
                "title": "قرآن حکیم اردو ترجمہ",
                "author": "مترجم",
                "page": 1,
                "snippet": f"⟦{q}⟧ کا متن",
            }
        ][:limit]


class _FakeHeaders:
    def __init__(self, values=None):
        self._values = {str(k).lower(): str(v) for k, v in (values or {}).items()}

    def items(self):
        return list(self._values.items())


class FakeHTTPResponse:
    def __init__(self, status, body, headers=None):
        if isinstance(body, (dict, list)):
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers = {"Content-Type": "application/json", **(headers or {})}
        elif isinstance(body, str):
            raw = body.encode("utf-8")
        else:
            raw = body or b""
        self.status = status
        self._raw = raw
        self.headers = _FakeHeaders(headers)

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeHttpBackend:
    """Small in-memory stand-in for the backend's /.well-known/mcp.json and /mcp."""

    def __init__(self, manifest_endpoint="__BASE_URL__/mcp"):
        self.manifest_endpoint = manifest_endpoint
        self.requests = []

    def __call__(self, req, timeout=20):
        url = req.full_url
        method = req.get_method()
        if method == "GET" and url.endswith("/.well-known/mcp.json"):
            self.requests.append({"url": url, "method": method})
            base = url[: -len("/.well-known/mcp.json")]
            return FakeHTTPResponse(200, {
                "name": "al-maktaba",
                "transport": "streamable-http",
                "endpoint": self.manifest_endpoint,
                "auth": {"type": "none"},
                "tools": [{"name": "search_books"}],
            })
        if method == "POST" and url.endswith("/mcp"):
            payload = json.loads(req.data.decode("utf-8"))
            self.requests.append({"url": url, "method": method, "payload": payload})
            msg_method = payload.get("method")
            if msg_method == "initialize":
                return FakeHTTPResponse(200, {
                    "jsonrpc": "2.0",
                    "id": payload.get("id"),
                    "result": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {"name": "al-maktaba-catalog", "version": "0.1.0"},
                    },
                })
            if msg_method == "notifications/initialized":
                return FakeHTTPResponse(202, b"")
            if msg_method == "tools/list":
                return FakeHTTPResponse(200, {
                    "jsonrpc": "2.0",
                    "id": payload.get("id"),
                    "result": {
                        "tools": [
                            {"name": "search_books", "description": "Search catalog"},
                            {"name": "get_library_page", "description": "Read page"},
                        ]
                    },
                })
            if msg_method == "tools/call":
                params = payload.get("params") or {}
                text = json.dumps({"tool": params.get("name"), "arguments": params.get("arguments") or {}}, ensure_ascii=False)
                return FakeHTTPResponse(200, {
                    "jsonrpc": "2.0",
                    "id": payload.get("id"),
                    "result": {"content": [{"type": "text", "text": text}], "isError": False},
                })
            return FakeHTTPResponse(200, {
                "jsonrpc": "2.0",
                "id": payload.get("id"),
                "error": {"code": -32601, "message": f"method not found: {msg_method}"},
            })
        raise AssertionError(f"unexpected request: {method} {url}")


def _fake_podcast():
    def daily_reading(catalog, library, date_str=None, lang="ur"):
        return {
            "date": date_str or "2026-12-21",
            "lang": lang,
            "book": {"lang": lang, "book_id": "quran-urdu", "title": "قرآن حکیم اردو ترجمہ"},
            "page": 1,
            "text": "پہلا صفحہ کا متن",
            "attribution": "Al-Maktaba",
        }

    def list_episodes(lang, gender, base_dir="/data/maktaba/audio"):
        return [{
            "date": "2026-12-21",
            "lang": lang,
            "gender": gender,
            "title": f"Daily {lang} {gender}",
            "audio_file": f"/data/maktaba/audio/daily/{lang}/{gender}/2026-12-21.mp3",
        }]

    return types.SimpleNamespace(daily_reading=daily_reading, list_episodes=list_episodes)


def _payload_text(response):
    self_result = response["result"]
    return json.loads(self_result["content"][0]["text"])


class HandleRpcTests(unittest.TestCase):
    def setUp(self):
        self.catalog = FakeCatalog()
        self.library = FakeLibrary()
        self.search = FakeSearch()

    def rpc(self, payload):
        return server_mod.handle_rpc(
            payload, catalog=self.catalog, library=self.library, search=self.search
        )

    def call(self, name, arguments=None):
        return self.rpc({
            "jsonrpc": "2.0",
            "id": 9,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        })

    def test_initialize_notification_ping(self):
        init = self.rpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2024-11-05"},
        })
        self.assertEqual(init["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(init["result"]["serverInfo"]["name"], "al-maktaba-catalog")
        self.assertIn("tools", init["result"]["capabilities"])
        self.assertIn("resources", init["result"]["capabilities"])
        self.assertIsNone(self.rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        ping = self.rpc({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(ping["result"], {})

    def test_tools_list_has_old_and_new_tools(self):
        response = self.rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tools = {tool["name"] for tool in response["result"]["tools"]}
        expected = {
            "search_books", "get_book", "get_stats", "list_filters", "list_authors", "get_author",
            "search_library", "get_library_book", "get_library_page", "get_daily_reading",
            "list_podcast_episodes", "export_notebook",
        }
        self.assertEqual(tools, expected)
        for tool in response["result"]["tools"]:
            self.assertIn("description", tool)
            self.assertEqual(tool["inputSchema"]["type"], "object")

    def test_existing_catalog_tools_still_work(self):
        result = self.call("search_books", {"q": "نماز", "lang": "ur", "limit": 5})
        self.assertFalse(result["result"]["isError"])
        data = _payload_text(result)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["query"]["lang"], "ur")

        stats = _payload_text(self.call("get_stats"))
        self.assertEqual(stats["total_books"], 9)

        missing = self.call("get_book", {"lang": "ur", "book_id": "missing"})
        self.assertTrue(missing["result"]["isError"])

        # Legacy positional call_tool signature still works.
        legacy = server_mod.call_tool(self.catalog, "get_stats", {})
        self.assertEqual(json.loads(legacy["content"][0]["text"])["total_books"], 9)

    def test_unknown_tool_and_unknown_method(self):
        unknown_tool = self.call("not_a_tool")
        self.assertEqual(unknown_tool["error"]["code"], -32602)
        unknown_method = self.rpc({"jsonrpc": "2.0", "id": 4, "method": "bogus/method"})
        self.assertEqual(unknown_method["error"]["code"], -32601)

    def test_library_tools(self):
        book = _payload_text(self.call("get_library_book", {"lang": "ur", "book_id": "quran-urdu"}))
        self.assertEqual(book["title"], "قرآن حکیم اردو ترجمہ")

        missing_book = self.call("get_library_book", {"lang": "ur", "book_id": "nope"})
        self.assertTrue(missing_book["result"]["isError"])

        page = _payload_text(self.call("get_library_page", {"lang": "ur", "book_id": "quran-urdu", "page": 2}))
        self.assertEqual(page["page"], 2)
        self.assertEqual(page["text"], "دوسرا صفحہ کا متن")
        self.assertTrue(page["has_prev"])
        self.assertFalse(page["has_next"])

        bad_page = self.call("get_library_page", {"lang": "ur", "book_id": "quran-urdu", "page": 99})
        self.assertTrue(bad_page["result"]["isError"])
        self.assertIn("page must be between", _payload_text(bad_page)["error"])

    def test_library_tools_resilient_without_library(self):
        response = server_mod.handle_rpc(
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "get_library_book", "arguments": {"lang": "ur", "book_id": "quran-urdu"}}},
            catalog=self.catalog, library=None, search=None,
        )
        self.assertTrue(response["result"]["isError"])
        self.assertIn("library is not available", _payload_text(response)["error"])

        response = server_mod.handle_rpc(
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
             "params": {"name": "search_library", "arguments": {"q": "نماز"}}},
            catalog=self.catalog, library=None, search=None,
        )
        self.assertTrue(response["result"]["isError"])

    def test_search_library_uses_search_client_and_falls_back_to_library(self):
        with_search = _payload_text(self.call("search_library", {"q": "نماز", "lang": "ur", "limit": 5}))
        self.assertEqual(with_search["source"], "search")
        self.assertEqual(with_search["total"], 1)
        self.assertIn("نماز", with_search["results"][0]["snippet"])

        # No search client -> metadata fallback over the library.
        response = server_mod.handle_rpc(
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
             "params": {"name": "search_library", "arguments": {"q": "quran", "lang": "ur"}}},
            catalog=self.catalog, library=self.library, search=None,
        )
        fallback = _payload_text(response)
        self.assertEqual(fallback["source"], "library_metadata")
        self.assertEqual(fallback["results"][0]["book_id"], "quran-urdu")

        # Search client raising falls back when library is available.
        class BrokenSearch:
            def search_books(self, *args, **kwargs):
                raise RuntimeError("search index unavailable")

        response = server_mod.handle_rpc(
            {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
             "params": {"name": "search_library", "arguments": {"q": "fiqh"}}},
            catalog=self.catalog, library=self.library, search=BrokenSearch(),
        )
        data = _payload_text(response)
        self.assertEqual(data["source"], "library_metadata")
        self.assertEqual(data["results"][0]["book_id"], "fiqh-ar")

    def test_daily_and_podcast_tools_with_fake_podcast(self):
        fake = _fake_podcast()
        import maktaba

        with mock.patch.dict(sys.modules, {"maktaba.podcast": fake}), \
                mock.patch.object(maktaba, "podcast", fake, create=True):
            daily = _payload_text(self.call("get_daily_reading", {"lang": "ur", "date": "2026-12-21"}))
            self.assertEqual(daily["date"], "2026-12-21")
            self.assertEqual(daily["page"], 1)
            self.assertEqual(daily["text"], "پہلا صفحہ کا متن")

            episodes = _payload_text(self.call("list_podcast_episodes", {"lang": "ur", "gender": "female"}))
            self.assertEqual(episodes["total"], 1)
            self.assertEqual(episodes["episodes"][0]["gender"], "female")

            invalid = self.call("list_podcast_episodes", {"gender": "robot"})
            self.assertTrue(invalid["result"]["isError"])

    def test_daily_without_library_uses_empty_library(self):
        fake = _fake_podcast()
        import maktaba

        with mock.patch.dict(sys.modules, {"maktaba.podcast": fake}), \
                mock.patch.object(maktaba, "podcast", fake, create=True):
            response = server_mod.handle_rpc(
                {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                 "params": {"name": "get_daily_reading", "arguments": {"lang": "ur"}}},
                catalog=self.catalog, library=None, search=None,
            )
        self.assertFalse(response["result"]["isError"])
        self.assertEqual(_payload_text(response)["lang"], "ur")

    def test_export_notebook_markdown_and_json(self):
        md = _payload_text(self.call("export_notebook", {"lang": "ur", "book_id": "quran-urdu", "format": "markdown"}))
        self.assertEqual(md["format"], "markdown")
        self.assertEqual(md["book_count"], 1)
        self.assertEqual(md["page_count"], 2)
        self.assertIn("قرآن حکیم اردو ترجمہ", md["content"])
        self.assertIn("مترجم", md["content"])
        self.assertIn("### Page 1", md["content"])
        self.assertIn("دوسرا صفحہ کا متن", md["content"])

        as_json = _payload_text(self.call("export_notebook", {"lang": "ur", "book_id": "quran-urdu", "format": "json"}))
        self.assertEqual(as_json["format"], "json")
        self.assertIsInstance(as_json["content"], dict)
        self.assertEqual(as_json["content"]["books"][0]["title"], "قرآن حکیم اردو ترجمہ")
        self.assertEqual(as_json["content"]["books"][0]["pages"][0]["text"], "پہلا صفحہ کا متن")

        invalid = self.call("export_notebook", {"format": "pdf"})
        self.assertTrue(invalid["result"]["isError"])

        missing = self.call("export_notebook", {"lang": "ur", "book_id": "nope"})
        self.assertTrue(missing["result"]["isError"])

    def test_export_notebook_without_filter_limits_books(self):
        data = _payload_text(self.call("export_notebook", {"limit": 1, "format": "json"}))
        self.assertEqual(data["book_count"], 1)
        self.assertEqual(data["page_count"], 2)
        self.assertEqual(data["content"]["books"][0]["book_id"], "quran-urdu")

    def test_resources_list_and_read(self):
        listed = self.rpc({"jsonrpc": "2.0", "id": 11, "method": "resources/list"})
        uris = {item["uri"] for item in listed["result"]["resources"]}
        self.assertIn("maktaba://catalog/stats", uris)
        self.assertIn("maktaba://library/books", uris)
        self.assertIn("maktaba://podcast/daily", uris)

        stats = self.rpc({"jsonrpc": "2.0", "id": 12, "method": "resources/read",
                          "params": {"uri": "maktaba://catalog/stats"}})
        content = stats["result"]["contents"][0]
        self.assertEqual(content["mimeType"], "application/json")
        self.assertEqual(json.loads(content["text"])["total_books"], 9)

        books = self.rpc({"jsonrpc": "2.0", "id": 13, "method": "resources/read",
                          "params": {"uri": "maktaba://library/books?lang=ur&limit=1"}})
        payload = json.loads(books["result"]["contents"][0]["text"])
        self.assertEqual(payload["books"][0]["book_id"], "quran-urdu")

        missing = self.rpc({"jsonrpc": "2.0", "id": 14, "method": "resources/read",
                            "params": {"uri": "maktaba://nope/missing"}})
        self.assertEqual(missing["error"]["code"], -32602)

    def test_invalid_payload(self):
        response = server_mod.handle_rpc(["not", "a", "dict"], catalog=self.catalog)
        self.assertEqual(response["error"]["code"], -32600)


class DiscoverTests(unittest.TestCase):
    def test_discover_manifest_resolves_placeholder(self):
        backend = FakeHttpBackend(manifest_endpoint="__BASE_URL__/mcp")
        with mock.patch.object(discover_mod.urllib.request, "urlopen", side_effect=backend):
            manifest, endpoint = discover_mod.discover_manifest("http://example.test/")
        self.assertEqual(endpoint, "http://example.test/mcp")
        self.assertEqual(manifest["transport"], "streamable-http")
        self.assertEqual(backend.requests[0]["method"], "GET")
        self.assertEqual(backend.requests[0]["url"], "http://example.test/.well-known/mcp.json")

    def test_discover_manifest_relative_endpoint(self):
        backend = FakeHttpBackend(manifest_endpoint="/custom-mcp")
        with mock.patch.object(discover_mod.urllib.request, "urlopen", side_effect=backend):
            _, endpoint = discover_mod.discover_manifest("https://host.example")
        self.assertEqual(endpoint, "https://host.example/custom-mcp")

    def test_run_discover_full_sequence_with_call(self):
        backend = FakeHttpBackend()
        with mock.patch.object(discover_mod.urllib.request, "urlopen", side_effect=backend):
            result = discover_mod.run_discover(
                base_url="http://127.0.0.1:8080/",
                list_tools=True,
                call_tool="get_library_page",
                arguments={"lang": "ur", "book_id": "quran-urdu", "page": 2},
            )
        posts = [req for req in backend.requests if req["method"] == "POST"]
        methods = [req["payload"]["method"] for req in posts]
        self.assertEqual(methods, ["initialize", "notifications/initialized", "tools/list", "tools/call"])
        self.assertEqual(posts[0]["payload"]["params"]["protocolVersion"], "2024-11-05")
        self.assertNotIn("id", posts[1]["payload"])
        self.assertEqual(posts[2]["payload"]["params"], {})
        self.assertEqual(posts[3]["payload"]["params"]["name"], "get_library_page")
        self.assertEqual(posts[3]["payload"]["params"]["arguments"]["page"], 2)
        self.assertEqual(result["endpoint"], "http://127.0.0.1:8080/mcp")
        self.assertEqual(result["initialize"]["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(
            [tool["name"] for tool in result["tools"]["result"]["tools"]],
            ["search_books", "get_library_page"],
        )
        call_payload = json.loads(result["call"]["result"]["content"][0]["text"])
        self.assertEqual(call_payload["tool"], "get_library_page")
        self.assertEqual(call_payload["arguments"]["page"], 2)

    def test_run_discover_direct_url_skips_manifest(self):
        backend = FakeHttpBackend()
        with mock.patch.object(discover_mod.urllib.request, "urlopen", side_effect=backend):
            result = discover_mod.run_discover(url="http://127.0.0.1:8080/mcp")
        self.assertEqual(result["endpoint"], "http://127.0.0.1:8080/mcp")
        self.assertNotIn("manifest", result)
        methods = [req["payload"]["method"] for req in backend.requests if req["method"] == "POST"]
        self.assertNotIn("notifications/initialized", methods[:1])
        self.assertEqual(methods[:3], ["initialize", "notifications/initialized", "tools/list"])

    def test_cli_list_prints_tools_json(self):
        backend = FakeHttpBackend()
        out = io.StringIO()
        with mock.patch.object(discover_mod.urllib.request, "urlopen", side_effect=backend), redirect_stdout(out):
            code = discover_mod.main(["--base-url", "http://127.0.0.1:8080", "--list"])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertEqual([tool["name"] for tool in data["tools"]], ["search_books", "get_library_page"])

    def test_cli_call_prints_result(self):
        backend = FakeHttpBackend()
        out = io.StringIO()
        with mock.patch.object(discover_mod.urllib.request, "urlopen", side_effect=backend), redirect_stdout(out):
            code = discover_mod.main([
                "--url", "http://127.0.0.1:8080/mcp",
                "--call", "search_books",
                "--args", '{"q": "نماز", "lang": "ur"}',
            ])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertFalse(data["isError"])
        inner = json.loads(data["content"][0]["text"])
        self.assertEqual(inner["arguments"]["q"], "نماز")

    def test_cli_usage_and_arg_errors(self):
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as ctx:
                discover_mod.main([])
        self.assertEqual(ctx.exception.code, 2)

        self.assertEqual(discover_mod.parse_args_json(""), {})
        self.assertEqual(discover_mod.parse_args_json('{"a": 1}'), {"a": 1})
        with self.assertRaises(ValueError):
            discover_mod.parse_args_json("not-json")
        with self.assertRaises(ValueError):
            discover_mod.parse_args_json("[1, 2]")

        backend = FakeHttpBackend()
        err = io.StringIO()
        with mock.patch.object(discover_mod.urllib.request, "urlopen", side_effect=backend), redirect_stderr(err):
            code = discover_mod.main(["--url", "http://127.0.0.1:8080/mcp", "--call", "x", "--args", "[]"])
        self.assertEqual(code, 2)
        self.assertIn("error", json.loads(err.getvalue()))

    def test_sse_response_parsing(self):
        sse = (
            "event: message\n"
            'data: {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2024-11-05"}}\n'
            "\n"
        )
        parsed = discover_mod._parse_sse(sse)
        self.assertEqual(parsed["result"]["protocolVersion"], "2024-11-05")


class ManifestAndDocsTests(unittest.TestCase):
    def test_openapi_spec(self):
        spec = json.loads((REPO_ROOT / "plugins" / "chatgpt" / "openapi.json").read_text(encoding="utf-8"))
        self.assertTrue(spec["openapi"].startswith("3.1"))
        self.assertEqual(spec["servers"][0]["url"], "__BASE_URL__")
        required_paths = {
            "/api/health", "/api/stats", "/api/books", "/api/book", "/api/library",
            "/api/library/search", "/api/reader", "/api/reader/search", "/api/daily",
            "/api/tts", "/api/notebook/export", "/feed/{lang}/{gender}.xml",
        }
        self.assertTrue(required_paths.issubset(set(spec["paths"])))
        for path in required_paths:
            operations = [method for method in ("get", "post") if method in spec["paths"][path]]
            self.assertTrue(operations, f"{path} has no operation")
            for method in operations:
                op = spec["paths"][path][method]
                self.assertIn("operationId", op)
                self.assertIn("responses", op)
                self.assertIn("200", op["responses"])
        # Every declared path parameter must be documented on the operation.
        for path, item in spec["paths"].items():
            placeholders = set(re.findall(r"\{([^}]+)\}", path))
            for method, op in item.items():
                declared = {p["name"] for p in op.get("parameters", []) if p.get("in") == "path"}
                self.assertEqual(placeholders, declared, f"{method.upper()} {path} path parameters mismatch")
        # Audio endpoint returns MP3 and TTS documents the text/page inputs.
        tts_params = {p["name"] for p in spec["paths"]["/api/tts"]["get"]["parameters"]}
        self.assertTrue({"lang", "gender", "text", "book_id", "page"}.issubset(tts_params))
        self.assertIn("audio/mpeg", spec["paths"]["/api/tts"]["get"]["responses"]["200"]["content"])

    def test_ai_plugin_manifest(self):
        raw = (REPO_ROOT / "plugins" / "chatgpt" / "ai-plugin.json").read_text(encoding="utf-8")
        manifest = json.loads(raw)
        self.assertEqual(manifest["schema_version"], "v1")
        self.assertEqual(manifest["auth"]["type"], "none")
        self.assertEqual(manifest["api"]["url"], "__BASE_URL__/openapi.json")
        self.assertEqual(manifest["logo_url"], "__BASE_URL__/icons/icon.svg")
        self.assertIn("__BASE_URL__", raw)

    def test_mcp_manifest_matches_server_tools(self):
        raw = (REPO_ROOT / "plugins" / "mcp.json").read_text(encoding="utf-8")
        manifest = json.loads(raw)
        self.assertEqual(manifest["endpoint"], "__BASE_URL__/mcp")
        self.assertEqual(manifest["transport"], "streamable-http")
        self.assertEqual(manifest["auth"]["type"], "none")
        self.assertEqual(manifest["protocol"], "2024-11-05")
        self.assertIn("__BASE_URL__", manifest["discovery_url"])
        manifest_tools = {tool["name"] for tool in manifest["tools"]}
        server_tools = {tool["name"] for tool in server_mod.TOOLS}
        self.assertEqual(manifest_tools, server_tools)

    def test_claude_plugin_files(self):
        config_path = REPO_ROOT / "plugins" / "claude" / "claude_desktop_config.example.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        server = config["mcpServers"]["al-maktaba"]
        self.assertEqual(server["command"], "/usr/bin/python3.12")
        self.assertIn("/data/work/al-maktaba-catalog/mcp/server.py", server["args"])
        self.assertEqual(server["env"]["MAKTABA_DB"], "/data/maktaba/catalog.sqlite")
        self.assertEqual(server["env"]["MAKTABA_LIBRARY_DB"], "/data/maktaba/library.sqlite")
        readme = (REPO_ROOT / "plugins" / "claude" / "README.md").read_text(encoding="utf-8")
        self.assertIn("__BASE_URL__/mcp", readme)
        self.assertIn("claude_desktop_config.example.json", readme)
        self.assertIn("stdio", readme.lower())

    def test_docs_cover_integrations(self):
        doc = (REPO_ROOT / "docs" / "PLUGINS_AND_APPS.md").read_text(encoding="utf-8")
        for needle in (
            "ChatGPT GPT Actions",
            "OpenAPI",
            "Claude",
            "MCP",
            "/api/notebook/export?format=markdown",
            "NotebookLM",
            "/feed/<lang>/<male|female>.xml",
            "PWA",
            "Gendered voice rule",
            "Roadmap",
            "Reading plans",
            "Offline packages",
            "RAG",
            "Notifications",
            "Native wrappers",
        ):
            self.assertIn(needle, doc)


if __name__ == "__main__":
    unittest.main()
