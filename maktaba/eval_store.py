"""Persistent management for OCR evaluation sets (used by Maktaba and Alahazratnetwork).

Stores eval sets and items as JSON with file locking and atomic renames. Page
images are content-addressed under ``root/images/`` so deleting an item never
breaks another item sharing the same scan.
"""
from __future__ import annotations

import contextlib
import copy
import datetime
import fcntl
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote

WORK_ERAS = ("early_h1_6", "classical_h7_10", "later_h11_15", "modern_digital", "unclassified")
LAYOUTS = ("dense_prose", "two_column", "table_index", "footnotes", "front_matter", "mixed", "other")
CATEGORIES = ("raster_only", "text_image", "dense_prose", "two_column", "table_index", "footnotes", "front_matter", "general")

_SAFE_IMAGE = re.compile(r"^[0-9a-f]{32,64}\.jpg$")


class EvalError(Exception):
    status = 400


class EvalNotFound(EvalError):
    status = 404


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def era_for_century(century: Optional[int]) -> str:
    if not century or century <= 0:
        return "unclassified"
    if century <= 6:
        return "early_h1_6"
    if century <= 10:
        return "classical_h7_10"
    if century <= 15:
        return "later_h11_15"
    return "unclassified"


def _clean_str(value: Any, max_len: int, default: str = "") -> str:
    if value is None:
        return default
    s = str(value)
    if len(s) > max_len:
        s = s[:max_len]
    return s


class EvalStore:
    def __init__(
        self,
        root: Path | str,
        meta_lookup: Optional[Callable[[str, str, int], Dict[str, Any]]] = None,
        image_lookup: Optional[Callable[[str, str, int, Dict[str, Any]], Optional[Path]]] = None,
        image_base_url: str = "/api/eval/images",
    ) -> None:
        self.root = Path(root)
        self.images_dir = self.root / "images"
        self.data_file = self.root / "sets.json"
        self.lock_file = self.root / ".sets.lock"
        self.meta_lookup = meta_lookup
        self.image_lookup = image_lookup
        self.image_base_url = image_base_url.rstrip("/")
        self.root.mkdir(parents=True, exist_ok=True)
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_file()

    def _ensure_file(self) -> None:
        if not self.data_file.is_file():
            self._save_unlocked({"version": 1, "sets": {}})

    @contextlib.contextmanager
    def _lock(self, exclusive: bool = True):
        with open(self.lock_file, "a+b") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _load(self) -> Dict[str, Any]:
        if not self.data_file.is_file():
            return {"version": 1, "sets": {}}
        try:
            data = json.loads(self.data_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"version": 1, "sets": {}}
        if not isinstance(data, dict) or not isinstance(data.get("sets"), dict):
            return {"version": 1, "sets": {}}
        return data

    def _save_unlocked(self, data: Dict[str, Any]) -> None:
        fd, tmp = tempfile.mkstemp(prefix=".sets.", suffix=".tmp", dir=str(self.root))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, self.data_file)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    # -- serialization ----------------------------------------------------
    def _public_item(self, item: Dict[str, Any], with_text: bool = True) -> Dict[str, Any]:
        out = dict(item)
        image_file = str(out.pop("image_file", "") or "")
        out["image_url"] = f"{self.image_base_url}/{quote(image_file)}" if image_file else ""
        out["has_reference"] = bool((out.get("reference_text") or "").strip())
        out["reference_chars"] = len(out.get("reference_text") or "")
        if not with_text:
            out.pop("reference_text", None)
        return out

    def _public_set(self, s: Dict[str, Any], with_items: bool = False) -> Dict[str, Any]:
        items = list((s.get("items") or {}).values())
        out = {k: v for k, v in s.items() if k != "items"}
        out["item_count"] = len(items)
        out["reference_count"] = sum(1 for x in items if (x.get("reference_text") or "").strip())
        if with_items:
            items.sort(key=lambda x: (str(x.get("category") or ""), str(x.get("lang") or ""), str(x.get("book_id") or ""), int(x.get("page_no") or 0)))
            out["items"] = [self._public_item(x, with_text=True) for x in items]
        return out

    # -- sets -------------------------------------------------------------
    def list_sets(self) -> List[Dict[str, Any]]:
        with self._lock(exclusive=False):
            data = self._load()
            sets = [self._public_set(s, with_items=False) for s in data["sets"].values()]
        sets.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        return sets

    def create_set(
        self,
        name: str,
        description: str = "",
        strategy: str = "manual",
        set_id: Optional[str] = None,
        tags: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        name = _clean_str(name, 120).strip()
        if not name:
            raise EvalError("set name is required")
        sid = _clean_str(set_id, 80).strip() or uuid.uuid4().hex[:16]
        sid = re.sub(r"[^A-Za-z0-9_.-]", "", sid)
        if not sid:
            sid = uuid.uuid4().hex[:16]
        with self._lock():
            data = self._load()
            if sid in data["sets"]:
                raise EvalError(f"set id {sid} already exists")
            now = utc_now()
            entry = {
                "id": sid,
                "name": name,
                "description": _clean_str(description, 2000),
                "strategy": _clean_str(strategy, 80, "manual") or "manual",
                "tags": tags or {},
                "created_at": now,
                "updated_at": now,
                "items": {},
            }
            data["sets"][sid] = entry
            self._save_unlocked(data)
            return self._public_set(entry, with_items=True)

    def _get_set_unlocked(self, data: Dict[str, Any], set_id: str) -> Dict[str, Any]:
        s = data["sets"].get(str(set_id))
        if not s:
            raise EvalNotFound("eval set not found")
        return s

    def get_set(self, set_id: str) -> Dict[str, Any]:
        with self._lock(exclusive=False):
            data = self._load()
            return self._public_set(self._get_set_unlocked(data, set_id), with_items=True)

    def update_set(self, set_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock():
            data = self._load()
            s = self._get_set_unlocked(data, set_id)
            if "name" in patch:
                name = _clean_str(patch["name"], 120).strip()
                if not name:
                    raise EvalError("set name cannot be empty")
                s["name"] = name
            if "description" in patch:
                s["description"] = _clean_str(patch["description"], 2000)
            if "strategy" in patch:
                s["strategy"] = _clean_str(patch["strategy"], 80, s.get("strategy") or "manual")
            if "tags" in patch and isinstance(patch["tags"], dict):
                s["tags"] = patch["tags"]
            s["updated_at"] = utc_now()
            self._save_unlocked(data)
            return self._public_set(s, with_items=True)

    def delete_set(self, set_id: str) -> Dict[str, Any]:
        with self._lock():
            data = self._load()
            self._get_set_unlocked(data, set_id)
            del data["sets"][set_id]
            self._save_unlocked(data)
            return {"deleted": set_id}

    # -- items ------------------------------------------------------------
    def _store_image(self, src: Optional[Path]) -> str:
        if not src or not Path(src).is_file():
            return ""
        return self._store_image_bytes(Path(src).read_bytes())

    def _store_image_bytes(self, raw: bytes) -> str:
        if len(raw) < 64:
            return ""
        digest = hashlib.sha256(raw).hexdigest()
        dest = self.images_dir / f"{digest}.jpg"
        if not dest.is_file():
            tmp = self.images_dir / f".{digest}.{uuid.uuid4().hex}.tmp"
            tmp.write_bytes(raw)
            os.replace(tmp, dest)
        return f"{digest}.jpg"

    def _normalize_work_era(self, value: Any, century: Optional[int]) -> str:
        s = _clean_str(value, 40).strip()
        return s if s in WORK_ERAS else era_for_century(century)

    def _prepare_item(self, body: Dict[str, Any]) -> Dict[str, Any]:
        book_id = _clean_str(body.get("book_id"), 220).strip()
        if not book_id:
            raise EvalError("book_id is required")
        try:
            page_no = int(body.get("page_no", body.get("pdf_page", 0)))
        except (TypeError, ValueError):
            raise EvalError("page_no must be an integer")
        if page_no < 1 or page_no > 100000:
            raise EvalError("page_no out of range")
        lang = _clean_str(body.get("lang"), 16).strip().lower()

        meta: Dict[str, Any] = {}
        if self.meta_lookup:
            try:
                meta = self.meta_lookup(lang, book_id, page_no) or {}
            except Exception:
                meta = {}
        if not lang:
            lang = str(meta.get("lang") or "").lower()
        title = _clean_str(body.get("title") or meta.get("title") or book_id, 400)
        century = body.get("century", meta.get("century"))
        try:
            century = int(century) if century not in (None, "") else None
        except (TypeError, ValueError):
            century = None

        ref_text = body.get("reference_text")
        ref_source = _clean_str(body.get("reference_source"), 80)
        if ref_text is None and body.get("text") is not None and len(str(body.get("text"))) > 0:
            ref_text = body.get("text")
        if ref_text is None:
            ref_text = meta.get("reference_text") or ""
            if not ref_source and ref_text:
                ref_source = str(meta.get("reference_source") or "stored_library_text")
        ref_text = _clean_str(ref_text, 120000)
        if not ref_source:
            ref_source = "manual"

        category = _clean_str(body.get("category") or body.get("stratum") or meta.get("category") or "general", 60)
        work_era = self._normalize_work_era(body.get("work_era"), century)
        layout = _clean_str(body.get("layout") or meta.get("layout") or "dense_prose", 40)
        if layout not in LAYOUTS:
            layout = "other"
        notes = _clean_str(body.get("notes") or "", 4000)
        include = body.get("include", True)
        include = bool(include)

        image_file = ""
        if body.get("image_b64"):
            try:
                import base64
                raw_b64 = str(body["image_b64"])
                if raw_b64.startswith("data:") and "," in raw_b64:
                    raw_b64 = raw_b64.split(",", 1)[1]
                image_file = self._store_image_bytes(base64.b64decode(raw_b64))
            except Exception:
                image_file = ""
        elif not body.get("skip_image") and self.image_lookup:
            try:
                img_path = self.image_lookup(lang, book_id, page_no, meta)
                image_file = self._store_image(img_path)
            except Exception:
                image_file = ""
        return {
            "book_id": book_id, "page_no": page_no, "lang": lang, "title": title, "century": century,
            "ref_text": ref_text, "ref_source": ref_source, "category": category, "work_era": work_era,
            "layout": layout, "notes": notes, "include": include, "image_file": image_file,
        }

    def add_item(self, set_id: str, body: Dict[str, Any]) -> Tuple[Dict[str, Any], bool]:
        p = self._prepare_item(body)
        now = utc_now()
        with self._lock():
            data = self._load()
            s = self._get_set_unlocked(data, set_id)
            items = s.setdefault("items", {})
            for existing in items.values():
                if (str(existing.get("lang")) == p["lang"] and str(existing.get("book_id")) == p["book_id"]
                        and int(existing.get("page_no") or 0) == p["page_no"]):
                    if body.get("replace"):
                        existing.update(self._apply_item_patch(existing, body, p["ref_text"], p["category"], p["work_era"], p["layout"], p["notes"], p["include"], p["image_file"], now))
                        s["updated_at"] = now
                        self._save_unlocked(data)
                        return self._public_item(existing), False
                    return self._public_item(existing), False
            item = self._new_item_record(body, p, now)
            items[item["item_id"]] = item
            s["updated_at"] = now
            self._save_unlocked(data)
            return self._public_item(item), True

    @staticmethod
    def _new_item_record(body: Dict[str, Any], p: Dict[str, Any], now: str) -> Dict[str, Any]:
        item_id = uuid.uuid4().hex
        return {
            "item_id": item_id,
            "id": _clean_str(body.get("id"), 80) or f"eval_{item_id[:12]}",
            "lang": p["lang"], "book_id": p["book_id"], "title": p["title"], "page_no": p["page_no"],
            "pdf_page": p["page_no"], "category": p["category"], "work_era": p["work_era"],
            "century": p["century"], "layout": p["layout"], "notes": p["notes"],
            "reference_text": p["ref_text"], "reference_source": p["ref_source"],
            "include": p["include"], "image_file": p["image_file"],
            "metrics": body.get("metrics") if isinstance(body.get("metrics"), dict) else {},
            "created_at": now, "updated_at": now,
        }

    def import_items_bulk(self, set_id: str, items: List[Dict[str, Any]], replace: bool = True, chunk_size: int = 200) -> Dict[str, Any]:
        """Import up to 2,000 items in bounded transactions (one JSON load/save per chunk)."""
        if not isinstance(items, list) or len(items) > 2000:
            raise EvalError("items must be a list of at most 2,000 entries")
        created = updated = skipped = 0
        errors: List[str] = []
        size = max(1, int(chunk_size))
        for start in range(0, len(items), size):
            prepared: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
            for entry in items[start:start + size]:
                if not isinstance(entry, dict):
                    skipped += 1
                    continue
                body = dict(entry)
                if body.get("page_no") is None and body.get("pdf_page") is not None:
                    body["page_no"] = body.get("pdf_page")
                if body.get("reference_text") is None and isinstance(entry.get("reference_text_inline"), str):
                    body["reference_text"] = entry["reference_text_inline"]
                try:
                    prepared.append((body, self._prepare_item(body)))
                except EvalError as exc:
                    skipped += 1
                    errors.append(str(exc))
            now = utc_now()
            with self._lock():
                data = self._load()
                s = self._get_set_unlocked(data, set_id)
                imap = s.setdefault("items", {})
                index = {(str(v.get("lang")), str(v.get("book_id")), int(v.get("page_no") or 0)): k for k, v in imap.items()}
                dirty = False
                for body, p in prepared:
                    key = (p["lang"], p["book_id"], p["page_no"])
                    existing_key = index.get(key)
                    if existing_key is not None:
                        existing = imap[existing_key]
                        if replace or body.get("replace"):
                            existing.update(self._apply_item_patch(existing, body, p["ref_text"], p["category"], p["work_era"], p["layout"], p["notes"], p["include"], p["image_file"], now))
                            updated += 1
                            dirty = True
                        else:
                            skipped += 1
                        continue
                    rec = self._new_item_record(body, p, now)
                    imap[rec["item_id"]] = rec
                    index[key] = rec["item_id"]
                    created += 1
                    dirty = True
                if dirty:
                    s["updated_at"] = now
                    self._save_unlocked(data)
        return {"created": created, "updated": updated, "skipped": skipped, "errors": errors[:20], "set": self.get_set(set_id)}

    def _apply_item_patch(
        self,
        item: Dict[str, Any],
        patch: Dict[str, Any],
        ref_text: str,
        category: str,
        work_era: str,
        layout: str,
        notes: str,
        include: bool,
        image_file: str,
        now: str,
    ) -> Dict[str, Any]:
        return {
            "reference_text": ref_text,
            "reference_source": _clean_str(patch.get("reference_source") or item.get("reference_source") or "manual", 80),
            "category": category,
            "work_era": work_era,
            "layout": layout,
            "notes": notes,
            "include": include,
            **({"image_file": image_file} if image_file else {}),
            "updated_at": now,
        }

    def update_item(self, set_id: str, item_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock():
            data = self._load()
            s = self._get_set_unlocked(data, set_id)
            item = (s.get("items") or {}).get(item_id)
            if not item:
                raise EvalNotFound("eval item not found")
            now = utc_now()
            if "reference_text" in patch:
                item["reference_text"] = _clean_str(patch["reference_text"], 120000)
                if patch.get("reference_source"):
                    item["reference_source"] = _clean_str(patch["reference_source"], 80)
                else:
                    item["reference_source"] = "manual_edited"
            for key, max_len in (("category", 60), ("work_era", 40), ("layout", 40), ("title", 400), ("reference_source", 80), ("id", 80)):
                if key in patch:
                    item[key] = _clean_str(patch[key], max_len)
            if item.get("work_era") not in WORK_ERAS:
                item["work_era"] = era_for_century(item.get("century"))
            if item.get("layout") not in LAYOUTS:
                item["layout"] = "other"
            if "notes" in patch:
                item["notes"] = _clean_str(patch["notes"], 4000)
            if "include" in patch:
                item["include"] = bool(patch["include"])
            if "metrics" in patch and isinstance(patch["metrics"], dict):
                item["metrics"] = patch["metrics"]
            if "century" in patch:
                try:
                    item["century"] = int(patch["century"]) if patch["century"] not in (None, "") else None
                except (TypeError, ValueError):
                    item["century"] = None
            if patch.get("refresh_image") and self.image_lookup:
                try:
                    p = self.image_lookup(str(item["lang"]), str(item["book_id"]), int(item["page_no"]), {})
                    if p:
                        f = self._store_image(p)
                        if f:
                            item["image_file"] = f
                except Exception:
                    pass
            item["updated_at"] = now
            s["updated_at"] = now
            self._save_unlocked(data)
            return self._public_item(item)

    def reimport_item_text(self, set_id: str, item_id: str) -> Dict[str, Any]:
        with self._lock(exclusive=False):
            data = self._load()
            s = self._get_set_unlocked(data, set_id)
            item = copy.deepcopy((s.get("items") or {}).get(item_id) or None)
        if not item:
            raise EvalNotFound("eval item not found")
        if not self.meta_lookup:
            raise EvalError("no page text source configured")
        meta = self.meta_lookup(str(item["lang"]), str(item["book_id"]), int(item["page_no"])) or {}
        return self.update_item(set_id, item_id, {
            "reference_text": meta.get("reference_text") or "",
            "reference_source": meta.get("reference_source") or "stored_library_text",
        })

    def delete_item(self, set_id: str, item_id: str) -> Dict[str, Any]:
        with self._lock():
            data = self._load()
            s = self._get_set_unlocked(data, set_id)
            if item_id not in (s.get("items") or {}):
                raise EvalNotFound("eval item not found")
            del s["items"][item_id]
            s["updated_at"] = utc_now()
            self._save_unlocked(data)
            return {"deleted": item_id, "set_id": set_id}

    # -- import / export --------------------------------------------------
    def export_manifest(self, set_id: str) -> Dict[str, Any]:
        with self._lock(exclusive=False):
            data = self._load()
            s = copy.deepcopy(self._get_set_unlocked(data, set_id))
        pages = []
        for item in s.get("items", {}).values():
            if not item.get("include", True):
                continue
            image_file = item.get("image_file") or ""
            ref_text = item.get("reference_text") or ""
            pages.append({
                "id": item.get("id") or item["item_id"],
                "item_id": item["item_id"],
                "site": "alahazratnetwork" if str(item.get("book_id") or "").startswith("alahazratnetwork:") else "maktaba",
                "lang": item.get("lang"),
                "book_id": item.get("book_id"),
                "title": item.get("title"),
                "pdf_page": item.get("page_no"),
                "page_no": item.get("page_no"),
                "category": item.get("category"),
                "work_era": item.get("work_era"),
                "century": item.get("century"),
                "layout": item.get("layout"),
                "notes": item.get("notes"),
                "reference_text": ref_text,
                "reference_source": item.get("reference_source"),
                "reference_sha256": hashlib.sha256(ref_text.encode("utf-8")).hexdigest(),
                "image": f"images/{image_file}" if image_file else "",
                "image_url": f"{self.image_base_url}/{quote(image_file)}" if image_file else "",
                "metrics": item.get("metrics") or {},
            })
        pages.sort(key=lambda p: (str(p.get("work_era")), str(p.get("lang")), str(p.get("book_id")), int(p.get("pdf_page") or 0)))
        return {
            "version": 1,
            "name": s.get("name"),
            "set_id": s.get("id"),
            "description": s.get("description"),
            "strategy": s.get("strategy"),
            "created_at": s.get("created_at"),
            "exported_at": utc_now(),
            "pages": pages,
        }

    def export_zip_bytes(self, set_id: str) -> bytes:
        manifest = self.export_manifest(set_id)
        with self._lock(exclusive=False):
            s = copy.deepcopy(self._load()["sets"].get(set_id) or {})
        by_item = {x.get("item_id"): x for x in (s.get("items") or {}).values()}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            # Write manifest with relative paths matching bundle contents.
            m_out = copy.deepcopy(manifest)
            for p in m_out["pages"]:
                iid = p["item_id"]
                orig = by_item.get(iid) or {}
                p["image"] = f"images/{p['id']}.jpg" if orig.get("image_file") else ""
                p["reference"] = f"references/{p['id']}.txt"
            zf.writestr("manifest.json", json.dumps(m_out, ensure_ascii=False, indent=2) + "\n")
            for p in m_out["pages"]:
                orig = by_item.get(p["item_id"]) or {}
                if orig.get("image_file"):
                    fp = self.images_dir / str(orig["image_file"])
                    if fp.is_file():
                        zf.write(fp, f"images/{p['id']}.jpg")
                zf.writestr(f"references/{p['id']}.txt", p.get("reference_text") or "")
        return buf.getvalue()

    def import_items(self, set_id: str, items: List[Dict[str, Any]], replace: bool = True) -> Dict[str, Any]:
        if not isinstance(items, list):
            raise EvalError("items must be a list")
        if len(items) > 2000:
            raise EvalError("too many items in one import (max 2000)")
        created = updated = skipped = 0
        errors = []
        for entry in items:
            if not isinstance(entry, dict):
                skipped += 1
                continue
            body = dict(entry)
            if body.get("page_no") is None and body.get("pdf_page") is not None:
                body["page_no"] = body.get("pdf_page")
            if body.get("reference_text") is None and isinstance(entry.get("reference_text_inline"), str):
                body["reference_text"] = entry["reference_text_inline"]
            try:
                _, was_created = self.add_item(set_id, body)
                if was_created:
                    created += 1
                elif replace:
                    # find matching item and update with supplied fields
                    s = self.get_set(set_id)
                    target = next((x for x in s["items"] if x["lang"] == (body.get("lang") or "").lower()
                                   and x["book_id"] == body.get("book_id")
                                   and int(x["page_no"]) == int(body.get("page_no") or 0)), None)
                    if target and ("reference_text" in body or "category" in body or "work_era" in body or "layout" in body):
                        patch = {k: body[k] for k in ("reference_text", "reference_source", "category", "work_era", "layout", "notes", "century") if k in body}
                        self.update_item(set_id, target["item_id"], patch)
                        updated += 1
                    else:
                        skipped += 1
                else:
                    skipped += 1
            except EvalError as exc:
                skipped += 1
                errors.append(str(exc))
        return {"created": created, "updated": updated, "skipped": skipped, "errors": errors[:20], "set": self.get_set(set_id)}

    def image_path(self, filename: str) -> Optional[Path]:
        name = os.path.basename(str(filename or ""))
        if not _SAFE_IMAGE.match(name):
            return None
        p = self.images_dir / name
        return p if p.is_file() else None

    def prefill(self, lang: str, book_id: str, page_no: int) -> Dict[str, Any]:
        meta = self.meta_lookup(lang, book_id, page_no) if self.meta_lookup else {}
        meta = meta or {}
        return {
            "lang": meta.get("lang") or lang,
            "book_id": book_id,
            "page_no": page_no,
            "title": meta.get("title") or book_id,
            "reference_text": meta.get("reference_text") or "",
            "reference_source": meta.get("reference_source") or "stored_library_text",
            "work_era": era_for_century(meta.get("century")),
            "century": meta.get("century"),
            "category": meta.get("category") or ("raster_only" if meta.get("content_source") == "vlm_ocr" else "text_image"),
        }
