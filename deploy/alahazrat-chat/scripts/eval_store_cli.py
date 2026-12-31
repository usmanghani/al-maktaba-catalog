#!/usr/bin/env python3
"""CLI adapter around maktaba.eval_store for the Alahazratnetwork PHP viewer bridge.

Invoked by ``ocr.alahazratnetwork.org/eval_api.php`` with a JSON payload on stdin.
Never prints secrets; on error emits a JSON object {"error": ..., "status": ...}
and exits non-zero.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HOME = Path.home()
APP_ROOT = HOME / "alahazrat-chat"
LIBS_ROOT = HOME / "chat-libs"
for p in (str(LIBS_ROOT), str(APP_ROOT), str(APP_ROOT / "app")):
    if p not in sys.path:
        sys.path.insert(0, p)

from maktaba.eval_store import EvalError, EvalNotFound, EvalStore  # noqa: E402

SITE_ROOT = HOME / "alahazratnetwork.org"
VIEWER_JSON = HOME / "ocr.alahazratnetwork.org" / "ocr-data.json"
PAGE_CACHE = HOME / "ocr-eval" / "page-cache"


class AlahazratPageSource:
    def __init__(self) -> None:
        self._viewer_cache = None

    def _viewer_map(self) -> dict:
        if self._viewer_cache is None:
            try:
                data = json.loads(VIEWER_JSON.read_text(encoding="utf-8"))
                self._viewer_cache = {str(b.get("id")): b for b in (data.get("books") or [])}
            except Exception:
                self._viewer_cache = {}
        return self._viewer_cache

    def _mysql_row(self, book_id: str) -> dict:
        try:
            from maktaba.mysql_store import connect, settings_from_env
            con = connect(settings_from_env())
            try:
                cur = con.cursor()
                cur.execute("SELECT * FROM library WHERE book_id=%s LIMIT 1", (book_id,))
                return cur.fetchone() or {}
            finally:
                con.close()
        except Exception:
            return {}

    def meta_lookup(self, lang: str, book_id: str, page_no: int) -> dict:
        v = self._viewer_map().get(book_id) or {}
        row = self._mysql_row(book_id)
        out_lang = (lang or (row.get("lang") or "") or v.get("lang") or "")
        text = ""
        try:
            from maktaba.mysql_store import connect, settings_from_env
            con = connect(settings_from_env())
            try:
                cur = con.cursor()
                cur.execute(
                    "SELECT text FROM library_pages WHERE book_id=%s AND page_no=%s LIMIT 1",
                    (book_id, int(page_no)),
                )
                r = cur.fetchone()
                if r and r.get("text"):
                    text = str(r["text"])
            finally:
                con.close()
        except Exception:
            text = ""
        cs = str(row.get("content_source") or v.get("content_source") or "")
        local_pdf = str(row.get("local_path") or v.get("local_path") or "")
        return {
            "lang": out_lang,
            "title": row.get("title") or v.get("title") or book_id,
            "author": row.get("author") or v.get("author") or "",
            "century": row.get("century"),
            "content_source": cs,
            "local_pdf": local_pdf,
            "pdf_url": v.get("pdf_url") or "",
            "reference_text": text,
            "reference_source": "vlm_ocr_stored" if cs == "vlm_ocr" else ("pdf_text_stored" if text else "manual"),
            "category": "raster_only" if cs == "vlm_ocr" else "text_image",
        }

    def _pdf_file(self, meta: dict) -> Path | None:
        lp = str(meta.get("local_pdf") or "")
        candidates = []
        if lp:
            p = Path(lp)
            candidates.append(p if p.is_absolute() else SITE_ROOT / p)
        pdf_url = str(meta.get("pdf_url") or "")
        marker = "alahazratnetwork.org/"
        if marker in pdf_url:
            candidates.append(SITE_ROOT / pdf_url.split(marker, 1)[1])
        for p in candidates:
            try:
                if p.is_file():
                    return p
            except OSError:
                continue
        return None

    def image_lookup(self, lang: str, book_id: str, page_no: int, meta: dict) -> Path | None:
        m = meta or self.meta_lookup(lang, book_id, page_no)
        pdf = self._pdf_file(m)
        if pdf is None:
            return None
        PAGE_CACHE.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha1(f"{book_id}:{page_no}".encode("utf-8")).hexdigest()[:24]
        out = PAGE_CACHE / f"{key}.jpg"
        if out.is_file() and out.stat().st_size > 1000:
            return out
        tmpdir = tempfile.mkdtemp(prefix="p-", dir=str(PAGE_CACHE))
        prefix = str(Path(tmpdir) / "page")
        try:
            subprocess.run(
                ["pdftoppm", "-f", str(int(page_no)), "-l", str(int(page_no)), "-singlefile", "-r", "120",
                 "-jpeg", "-jpegopt", "quality=85", str(pdf), prefix],
                check=False, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            produced = Path(prefix + ".jpg")
            if produced.is_file() and produced.stat().st_size > 0:
                os.replace(produced, out)
                return out
        except Exception:
            pass
        finally:
            try:
                Path(tmpdir).rmdir()
            except OSError:
                pass
        return None


def make_store() -> EvalStore:
    root = Path(os.environ.get("EVAL_STORE_DIR", str(HOME / "ocr-eval")))
    src = AlahazratPageSource()
    img_base = os.environ.get("EVAL_IMAGE_BASE", "https://www.alahazratnetwork.org/ocr-viewer/eval_api.php?route=images")
    return EvalStore(root, meta_lookup=src.meta_lookup, image_lookup=src.image_lookup, image_base_url=img_base)


def _mysql_book_pages(book_id: str, start=None, end=None):
    from maktaba.mysql_store import connect, settings_from_env
    con = connect(settings_from_env())
    try:
        cur = con.cursor()
        cur.execute("SELECT page_count, content_source, title FROM library WHERE book_id=%s LIMIT 1", (book_id,))
        brow = cur.fetchone() or {}
        if start is None or end is None:
            cur.execute("SELECT page_no, text FROM library_pages WHERE book_id=%s ORDER BY page_no", (book_id,))
        else:
            cur.execute(
                "SELECT page_no, text FROM library_pages WHERE book_id=%s AND page_no BETWEEN %s AND %s",
                (book_id, int(start), int(end)),
            )
        pages = {}
        for r in cur.fetchall():
            pages[int(r["page_no"])] = str(r.get("text") or "")
        return brow, pages
    finally:
        con.close()


def _format_pages_text(brow: dict, book_id: str, pages: dict) -> str:
    pc = max(int(brow.get("page_count") or 0), max(pages.keys(), default=0))
    out = [
        f"Title: {brow.get('title') or book_id}",
        f"Book ID: {book_id}",
        f"Source: {brow.get('content_source') or ''}",
        f"Pages: {pc}",
        "Extracted text with page numbers alongside the original book pages.",
        "",
    ]
    for n in range(1, pc + 1):
        t = (pages.get(n) or "").strip()
        out.extend(["=" * 64, f"PAGE {n} of {pc}", "=" * 64, "", t if t else "[No extracted text on this page]", ""])
    return "\n".join(out)


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    arg1 = sys.argv[2] if len(sys.argv) > 2 else ""
    arg2 = sys.argv[3] if len(sys.argv) > 3 else ""
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    body = json.loads(raw) if raw.strip() else {}
    store = make_store()

    try:
        if action == "list_sets":
            result = {"sets": store.list_sets()}
        elif action == "create_set":
            result = {"set": store.create_set(
                str(body.get("name") or ""), str(body.get("description") or ""),
                str(body.get("strategy") or "manual"), body.get("set_id"), body.get("tags"),
            )}
        elif action == "get_set":
            result = {"set": store.get_set(arg1)}
        elif action == "update_set":
            result = {"set": store.update_set(arg1, body)}
        elif action == "delete_set":
            store.delete_set(arg1)
            result = {"ok": True}
        elif action == "add_item":
            item, created = store.add_item(arg1, body)
            result = {"item": item, "created": created, "_http_status": 201 if created else 200}
        elif action == "update_item":
            result = {"item": store.update_item(arg1, arg2, body)}
        elif action == "delete_item":
            store.delete_item(arg1, arg2)
            result = {"ok": True}
        elif action == "reimport":
            result = {"item": store.reimport_item_text(arg1, arg2)}
        elif action == "import_items":
            items = body.get("items") or body.get("pages") or []
            result = store.import_items(arg1, items, replace=bool(body.get("replace", True)))
        elif action == "export_manifest":
            result = {"manifest": store.export_manifest(arg1)}
        elif action == "export_zip":
            exp_dir = Path(store.root) / "exports"
            exp_dir.mkdir(parents=True, exist_ok=True)
            safe = "".join(c for c in arg1 if c.isalnum() or c in "._-")[:80] or "eval-set"
            zp = exp_dir / f"{safe}.zip"
            zp.write_bytes(store.export_zip_bytes(arg1))
            result = {"zip_path": str(zp)}
        elif action == "prefill":
            page_no = int(body.get("page_no") or 1)
            result = {"prefill": store.prefill(str(body.get("lang") or ""), str(body.get("book_id") or ""), page_no)}
        elif action == "page_text":
            b_id = str(body.get("book_id") or "")
            if not b_id:
                raise EvalError("book_id is required")
            start = max(1, int(body.get("start") or 1))
            end = max(start, int(body.get("end") or start))
            if end - start + 1 > 50:
                raise EvalError("at most 50 pages per request")
            brow, pages = _mysql_book_pages(b_id, start, end)
            result = {
                "page_count": int(brow.get("page_count") or 0),
                "content_source": str(brow.get("content_source") or ""),
                "title": str(brow.get("title") or b_id),
                "pages": {str(k): v for k, v in pages.items()},
            }
        elif action == "book_text":
            b_id = str(body.get("book_id") or "")
            if not b_id:
                raise EvalError("book_id is required")
            brow, pages = _mysql_book_pages(b_id)
            result = {
                "title": str(brow.get("title") or b_id),
                "page_count": int(brow.get("page_count") or 0),
                "text": _format_pages_text(brow, b_id, pages),
            }
        elif action == "page_image":
            b_id = str(body.get("book_id") or "")
            pno = int(body.get("page_no") or 1)
            if not b_id or pno < 1 or pno > 100000:
                raise EvalError("book_id and a valid page_no are required")
            lang_v = str(body.get("lang") or "")
            src = AlahazratPageSource()
            meta = src.meta_lookup(lang_v, b_id, pno)
            p = src.image_lookup(lang_v, b_id, pno, meta)
            result = {"file": p.name if p else "", "size": p.stat().st_size if p and p.is_file() else 0}
        else:
            raise EvalError(f"unknown action {action}")
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except EvalError as exc:
        print(json.dumps({"error": str(exc), "status": int(getattr(exc, "status", 400))}, ensure_ascii=False))
        return 2
    except Exception as exc:
        print(json.dumps({"error": str(exc)[:300], "status": 500}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
