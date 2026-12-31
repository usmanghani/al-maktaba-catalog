#!/usr/bin/env python3
"""Publish the 1,000-page Opus-labeled OCR eval set to S3 and live eval managers.

Default (runs on EC2):
  * verifies every page has a non-empty Opus reference file
  * records reference_sha256 / reference_chars into manifest.json
  * uploads images/ and references/ via `aws s3 sync` to usmanghani-agentfs
  * builds and uploads bundle.tar (manifest + images + references) and writes a
    4-hour presigned download URL to /data/maktaba/eval1000_bundle_url.txt
  * imports the set into Maktaba's live EvalStore via import_items_bulk

``--import-only`` (runs on DreamHost with just the repo's maktaba/eval_store.py):
  imports an extracted bundle directory into the given EvalStore directory.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(Path.home() / "alahazrat-chat"), str(Path.home() / "chat-libs")):
    if p not in sys.path:
        sys.path.insert(0, p)

from maktaba.eval_store import EvalStore  # noqa: E402

BUCKET = "usmanghani-agentfs"
S3_PREFIX = "eval/ocr_stratified_1000"
SET_NAME = "Stratified held-out 1000 (Opus 5.6)"
SET_DESC = (
    "1,000-page stratified held-out OCR evaluation set (250 each ur/ar/hi/en; Hijri work-era, "
    "page-position role and raster/text-image strata) with verbatim references labeled by claude-opus-5-6."
)


def write_json_atomic(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def import_into_store(store: EvalStore, bundle_dir: Path, manifest: dict, set_name: str, desc: str) -> dict:
    pages = manifest["pages"]
    for item in pages:
        rp = bundle_dir / item["reference"]
        ip = bundle_dir / item["image"]
        if not rp.is_file() or not ip.is_file():
            raise SystemExit(f"missing reference or image for {item['id']}")

    # Optional baseline/4-strip metrics for the 48 original pages if results file exists.
    metrics_by_id: dict = {}
    m48res = bundle_dir.parent / "results_1017_metrics.json"
    if m48res.is_file():
        try:
            metrics_by_id = json.loads(m48res.read_text(encoding="utf-8"))
        except Exception:
            metrics_by_id = {}

    existing = next((s for s in store.list_sets() if s["name"] == set_name), None)
    if existing:
        sid = existing["id"]
    else:
        sid = store.create_set(set_name, description=desc, strategy="stratified-1000-opus56")["id"]

    created = updated = skipped = 0
    chunk_size = 200
    for start in range(0, len(pages), chunk_size):
        bodies = []
        for p in pages[start:start + chunk_size]:
            ref_text = (bundle_dir / p["reference"]).read_text(encoding="utf-8")
            img_b64 = base64.b64encode((bundle_dir / p["image"]).read_bytes()).decode("ascii")
            body = {
                "id": p["id"],
                "lang": p.get("lang") or "",
                "book_id": p["book_id"],
                "title": p.get("title") or p["book_id"],
                "page_no": int(p.get("page_no") or p.get("pdf_page") or 1),
                "category": p.get("category") or "raster_only",
                "work_era": p.get("work_era") or "unclassified",
                "century": p.get("century"),
                "layout": p.get("layout") or "other",
                "reference_text": ref_text,
                "reference_source": p.get("reference_source") or f"Opus 5.6 ({p.get('reference_model') or 'claude-opus-5-6'})",
                "notes": f"S3 PDF: {p.get('s3_key') or ''} · S3 page JPEG: {p.get('image_s3_key') or ''} · sha256(ref): {p.get('reference_sha256') or ''}",
                "image_b64": img_b64,
                "metrics": metrics_by_id.get(p["id"], {}),
            }
            bodies.append(body)
        r = store.import_items_bulk(sid, bodies, replace=True, chunk_size=chunk_size)
        created += r["created"]
        updated += r["updated"]
        skipped += r["skipped"]
        print(f"imported chunk {start // chunk_size + 1}: cumulative created={created} updated={updated} skipped={skipped}", flush=True)

    s = store.get_set(sid)
    first_img = next((it.get("image_url") for it in s.get("items", []) if it.get("image_url")), "")
    return {
        "set_id": sid, "name": s["name"], "item_count": s["item_count"],
        "reference_count": s["reference_count"], "created": created, "updated": updated,
        "skipped": skipped, "sample_image_url": first_img,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(ROOT / "eval" / "ocr_stratified_1000" / "manifest.json"))
    ap.add_argument("--import-only", action="store_true")
    ap.add_argument("--bundle-dir", default="")
    ap.add_argument("--store-dir", default="")
    ap.add_argument("--image-base-url", default="/api/eval/images")
    ap.add_argument("--set-name", default=SET_NAME)
    args = ap.parse_args()

    if args.import_only:
        bundle_dir = Path(args.bundle_dir)
        manifest = json.loads((bundle_dir / "manifest.json").read_text(encoding="utf-8"))
        store = EvalStore(args.store_dir, image_base_url=args.image_base_url)
        res = import_into_store(store, bundle_dir, manifest, args.set_name, SET_DESC)
        print(json.dumps(res, indent=2), flush=True)
        return 0 if res["item_count"] >= 1000 and res["reference_count"] >= 1000 else 1

    manifest_path = Path(args.manifest)
    base = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pages = manifest["pages"]

    labelled = 0
    for p in pages:
        rp = base / p["reference"]
        if rp.is_file() and rp.stat().st_size > 0:
            labelled += 1
            raw = rp.read_bytes()
            p["reference_sha256"] = hashlib.sha256(raw).hexdigest()
            p["reference_chars"] = len(raw.decode("utf-8"))
    manifest["teacher_labelled_pages"] = labelled
    write_json_atomic(manifest_path, manifest)
    print(f"labelled {labelled}/{len(pages)}", flush=True)
    if labelled < len(pages):
        print("not all pages labelled yet; aborting publish", flush=True)
        return 2

    # Sync page JPEGs and references to S3 (skips unchanged objects on resume).
    for sub, ctype in (("images", "image/jpeg"), ("references", "text/plain; charset=utf-8")):
        r = subprocess.run(
            ["aws", "s3", "sync", str(base / sub), f"s3://{BUCKET}/{S3_PREFIX}/{sub}",
             "--content-type", ctype, "--only-show-errors"],
            capture_output=True, text=True, timeout=1800,
        )
        if r.returncode != 0:
            print(f"S3 sync failed for {sub}: {r.stderr[:500]}", flush=True)
            return 3
        print(f"S3 sync complete: {sub}/", flush=True)

    # Build self-contained bundle.tar for DreamHost import and public ZIP export fallback.
    bundle_local = Path("/data/maktaba/eval1000_bundle.tar")
    with tarfile.open(bundle_local, "w") as tf:
        tf.add(manifest_path, arcname="manifest.json")
        for sub in ("references", "images"):
            for f in sorted((base / sub).iterdir()):
                if f.is_file() and not f.name.startswith("."):
                    tf.add(f, arcname=f"{sub}/{f.name}")
    subprocess.run(
        ["aws", "s3", "cp", str(bundle_local), f"s3://{BUCKET}/{S3_PREFIX}/bundle.tar",
         "--content-type", "application/x-tar", "--only-show-errors"],
        check=True, timeout=1800,
    )
    pr = subprocess.run(
        ["aws", "s3", "presign", f"s3://{BUCKET}/{S3_PREFIX}/bundle.tar", "--expires-in", "14400"],
        check=True, capture_output=True, text=True, timeout=30,
    )
    presigned = pr.stdout.strip()
    Path("/data/maktaba/eval1000_bundle_url.txt").write_text(presigned + "\n", encoding="utf-8")
    os.chmod("/data/maktaba/eval1000_bundle_url.txt", 0o600)
    print("bundle uploaded to S3 and presigned URL saved", flush=True)

    # Import into Maktaba live EvalStore.
    store_dir = os.environ.get("MAKTABA_EVAL_STORE_DIR", "/data/maktaba/ocr-eval")
    store = EvalStore(store_dir, image_base_url="/api/eval/images")
    res = import_into_store(store, base, manifest, args.set_name, SET_DESC)
    Path("/data/maktaba/eval1000_publish_result.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    print("Maktaba import result:", json.dumps({k: v for k, v in res.items() if k != "sample_image_url"}), flush=True)
    return 0 if res["item_count"] >= 1000 and res["reference_count"] >= 1000 else 4


if __name__ == "__main__":
    raise SystemExit(main())
