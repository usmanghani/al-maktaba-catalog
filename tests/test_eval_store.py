"""Tests for the shared EvalStore and Maktaba /api/eval HTTP endpoints."""

import http.client
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from maktaba.eval_store import EvalStore  # noqa: E402
from app.server import create_server  # noqa: E402
from tests.test_backend_features import FakeSearch, write_catalog_fixture, write_library_fixture  # noqa: E402


class EvalStoreUnitTests(unittest.TestCase):
    def test_crud_dedupe_export_import_and_image_safety(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # tiny fake jpg file for image copying
            img_src = root / "src.jpg"
            img_src.write_bytes(b"\xff\xd8\xff" + b"x" * 200)

            def meta(lang, book_id, page_no):
                return {"lang": lang or "ur", "title": "Book " + book_id, "century": 8,
                        "reference_text": f"page {page_no} text", "reference_source": "vlm_ocr_stored", "category": "raster_only"}

            def img(lang, book_id, page_no, m):
                return img_src

            st = EvalStore(root / "store", meta_lookup=meta, image_lookup=img)
            s = st.create_set("Urdu set", description="stratified", strategy="stratified")
            sid = s["id"]
            it, created = st.add_item(sid, {"book_id": "b1", "lang": "ur", "page_no": 5, "layout": "dense_prose"})
            self.assertTrue(created)
            self.assertEqual(it["reference_text"], "page 5 text")
            self.assertTrue(it["image_url"])
            self.assertEqual(it["work_era"], "classical_h7_10")

            # duplicate add returns existing
            same, created2 = st.add_item(sid, {"book_id": "b1", "lang": "ur", "page_no": 5})
            self.assertFalse(created2)
            self.assertEqual(same["item_id"], it["item_id"])

            up = st.update_item(sid, it["item_id"], {"reference_text": "edited", "notes": "n"})
            self.assertEqual(up["reference_source"], "manual_edited")

            zp = st.export_zip_bytes(sid)
            with zipfile.ZipFile(io.BytesIO(zp)) as zf:
                names = zf.namelist()
                self.assertIn("manifest.json", names)
                self.assertTrue(any(n.startswith("images/") for n in names))
                self.assertTrue(any(n.startswith("references/") for n in names))

            s2 = st.create_set("Imported")
            manifest = st.export_manifest(sid)
            res = st.import_items(s2["id"], manifest["pages"])
            self.assertEqual(res["created"], 1)
            self.assertEqual(st.get_set(s2["id"])["items"][0]["reference_text"], "edited")

            self.assertIsNone(st.image_path("../../sets.json"))
            self.assertIsNone(st.image_path("not-a-hash.jpg"))
            st.delete_item(sid, it["item_id"])
            self.assertEqual(st.get_set(sid)["item_count"], 0)


class EvalApiHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="maktaba-eval-api-"))
        cls.db_path = cls.tmp / "catalog.sqlite"
        write_catalog_fixture(cls.db_path)
        cls.library_db = cls.tmp / "library.sqlite"
        write_library_fixture(cls.library_db)
        cls.env = mock.patch.dict(os.environ, {
            "MAKTABA_DEV_LOGIN": "1",
            "MAKTABA_AUTH_USER": "admin",
            "MAKTABA_AUTH_PASSWORD": "test-admin-password",
            "MAKTABA_BUCKET": "",
            "MAKTABA_LIBRARY_DB": str(cls.library_db),
            "MAKTABA_EVAL_STORE_DIR": str(cls.tmp / "eval"),
            "MAKTABA_OCR_VIEWER_DATA": str(cls.tmp / "ocr-data.json"),
            "OPENROUTER_API_KEY": "",
            "MAKTABA_LLM_KEY_FILE": "/nonexistent-key-file",
            "MAKTABA_GOOGLE_CLIENT_ID": "",
            "MAKTABA_GOOGLE_CLIENT_SECRET": "",
        })
        cls.env.start()
        cls.server = create_server(
            str(cls.db_path), host="127.0.0.1", port=0, quiet=True,
            library_db=str(cls.library_db), search_client=FakeSearch(),
            audio_dir=str(cls.tmp / "audio"), users_db=str(cls.tmp / "users.sqlite"),
            artifacts_root=str(cls.tmp / "artifacts"),
        )
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.env.stop()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None, cookie=""):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        hdrs = {"Cookie": cookie} if cookie else {}
        if body is not None:
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=hdrs)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, data

    def test_auth_and_crud_over_http(self):
        st, _ = self.req("GET", "/api/eval/sets")
        self.assertEqual(st, 401)

        st, headers_body = self.request_login()
        cookie = st
        st, data = self.req("POST", "/api/eval/sets", {"name": "HTTP Set"}, cookie)
        self.assertEqual(st, 201)
        sid = json.loads(data)["set"]["id"]

        st, data = self.req("POST", f"/api/eval/sets/{sid}/items", {"lang": "ur", "book_id": "namaz-ki-ahmiyat", "page_no": 1}, cookie)
        self.assertIn(st, (200, 201))
        iid = json.loads(data)["item"]["item_id"]

        st, data = self.req("PATCH", f"/api/eval/sets/{sid}/items/{iid}", {"reference_text": "ref via http"}, cookie)
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(data)["item"]["reference_text"], "ref via http")

        st, data = self.req("GET", f"/api/eval/sets/{sid}/export", cookie=cookie)
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(data)["pages"][0]["reference_text"], "ref via http")

        st, data = self.req("DELETE", f"/api/eval/sets/{sid}", cookie=cookie)
        self.assertEqual(st, 200)

    def request_login(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        body = json.dumps({"email": "ev@example.com"}).encode()
        conn.request("POST", "/api/auth/dev-login", body=body, headers={"Content-Type": "application/json"})
        r = conn.getresponse(); r.read()
        cookie = (r.getheader("Set-Cookie") or "").split(";", 1)[0]
        conn.close()
        return cookie, ""


class BulkImportTests(unittest.TestCase):
    def test_import_items_bulk_creates_updates_and_skips(self):
        import base64
        import io
        import tempfile
        from pathlib import Path
        from PIL import Image
        from maktaba.eval_store import EvalStore

        with tempfile.TemporaryDirectory() as td:
            st = EvalStore(Path(td))
            s = st.create_set("Bulk")
            buf = io.BytesIO()
            Image.new("RGB", (320, 440), "white").save(buf, format="JPEG")
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            items = [{
                "lang": "ur", "book_id": f"b{i % 100}", "page_no": i + 1,
                "reference_text": f"صفحہ {i + 1}", "category": "raster_only", "image_b64": b64,
            } for i in range(450)]
            r1 = st.import_items_bulk(s["id"], items, replace=True, chunk_size=200)
            self.assertEqual(r1["created"], 450)
            self.assertEqual(r1["set"]["item_count"], 450)
            self.assertEqual(r1["set"]["reference_count"], 450)
            r2 = st.import_items_bulk(s["id"], items, replace=False)
            self.assertEqual(r2["skipped"], 450)
            r3 = st.import_items_bulk(s["id"], items[:10], replace=True)
            self.assertEqual(r3["updated"], 10)
            self.assertEqual(st.get_set(s["id"])["item_count"], 450)
