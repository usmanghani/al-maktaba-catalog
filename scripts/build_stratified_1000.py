#!/usr/bin/env python3
"""Build a 1,000-page stratified OCR eval manifest and page JPEGs.

Superset of the 48-page Opus set: keeps those 48 pages (references reused) and adds
new pages across ur, ar, hi, en (250 per language total), stratified by work era,
page-position role and content source (raster_only vlm_ocr ~75% / text_image pdftotext ~25%),
preferring one page per distinct book.

Images are stored under ``<out>/images`` (for Opus labeling). Canonical S3 keys and
original PDF S3 keys are recorded per manifest entry so repository consumers can
fetch exact page images without committing ~180 MB of JPEGs to git.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sqlite3
import sys
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from maktaba import page_render  # noqa: E402
from maktaba.eval_store import era_for_century  # noqa: E402

LANGS = ("ur", "ar", "hi", "en")
ERA_WEIGHTS = (("early_h1_6", 0.15), ("classical_h7_10", 0.20), ("later_h11_15", 0.25), ("unclassified", 0.40))
CAT_WEIGHTS = (("raster_only", 0.75), ("text_image", 0.25))
ROLE_WEIGHTS = (("prose", 0.50), ("front_matter", 0.25), ("end_apparatus", 0.25))


def page_in_role(rng: random.Random, page_count: int, role: str) -> int:
    n = max(20, int(page_count or 100))
    if role == "front_matter":
        return rng.randint(3, max(3, min(15, int(n * 0.12))))
    if role == "end_apparatus":
        lo = max(2, int(n * 0.88))
        return rng.randint(lo, max(lo, n - 2))
    return rng.randint(max(2, int(n * 0.20)), max(2, int(n * 0.78)))


def allocate(total: int, weights) -> dict:
    wsum = sum(w for _, w in weights) or 1.0
    raw = {k: total * (w / wsum) for k, w in weights}
    alloc = {k: int(v) for k, v in raw.items()}
    rem = total - sum(alloc.values())
    order = sorted(weights, key=lambda kv: raw[kv[0]] - alloc[kv[0]], reverse=True)
    for i in range(max(0, rem)):
        alloc[order[i % len(order)][0]] += 1
    return alloc


def write_json_atomic(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def prepare_one(out: Path, p: dict) -> tuple[dict, bool, str]:
    b = {
        "lang": p["lang"], "book_id": p["book_id"], "s3_prefix": p.get("s3_prefix") or "",
        "original_key": p.get("s3_key") or "", "original_size": p.get("original_size") or 0,
        "local_path": "",
    }
    img = page_render.ensure_page_image(p["lang"], p["book_id"], int(p["page_no"]), b)
    dst = out / p["image"]
    if img is None or not Path(img).is_file():
        return p, False, "ensure_page_image returned None"
    tmp_dst = dst.with_name(f".{dst.name}.{threading.get_ident()}.tmp")
    try:
        shutil.copyfile(img, tmp_dst)
        with Image.open(tmp_dst) as im:
            w, h = im.size
            if w < 200 or h < 200:
                return p, False, f"tiny image {w}x{h}"
            im.verify()
        os.replace(tmp_dst, dst)
        return p, True, ""
    except Exception as exc:
        return p, False, f"{type(exc).__name__}: {str(exc)[:120]}"
    finally:
        tmp_dst.unlink(missing_ok=True)


def prep_many(out: Path, pages: list[dict], workers: int) -> list[dict]:
    todo = [p for p in pages if not (out / p["image"]).is_file()]
    print(f"Image prep queue: {len(todo)} of {len(pages)}", flush=True)
    failures: list[str] = []
    done = 0
    lock = threading.Lock()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = [ex.submit(prepare_one, out, p) for p in todo]
        for fut in as_completed(futs):
            p, ok, err = fut.result()
            with lock:
                done += 1
                if not ok:
                    failures.append(p["id"])
                    if len(failures) <= 40 or len(failures) % 25 == 0:
                        print(f"IMAGE_FAIL {p['id']}: {err}", flush=True)
                if done % 25 == 0 or done == len(todo):
                    print(f"images progress: {done}/{len(todo)} ok={done - len(failures)} fail={len(failures)}", flush=True)
    return [p for p in pages if (out / p["image"]).is_file()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=20261231)
    ap.add_argument("--out", default=str(ROOT / "eval" / "ocr_stratified_1000"))
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    out = Path(args.out)
    images_dir = out / "images"
    refs_dir = out / "references"
    images_dir.mkdir(parents=True, exist_ok=True)
    refs_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out / "manifest.json"
    if manifest_path.is_file():
        existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        by_lang_ex = Counter(p["lang"] for p in existing.get("pages", []))
        target_each = args.target // len(LANGS)
        balanced = len(existing.get("pages", [])) == args.target and all(by_lang_ex.get(l) == target_each for l in LANGS)
        if balanced and all((out / p["image"]).is_file() for p in existing["pages"]):
            print(f"balanced manifest already complete with {len(existing['pages'])} pages: {dict(by_lang_ex)}", flush=True)
            return 0
        print("existing manifest is unbalanced or incomplete — regenerating balanced manifest (reusing matching cached images)", flush=True)

    rng = random.Random(args.seed)
    lib_db = Path(os.environ.get("MAKTABA_LIBRARY_DB", "/data/maktaba/library.sqlite"))
    con = sqlite3.connect(f"file:{lib_db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row

    base48 = ROOT / "eval" / "ocr_stratified"
    m48 = json.loads((base48 / "manifest.json").read_text(encoding="utf-8"))
    pages: list[dict] = []
    for p in m48.get("pages", [])[:48]:
        e = dict(p)
        e["in_48_set"] = True
        dst_img = images_dir / f"{e['id']}.jpg"
        if not dst_img.is_file():
            shutil.copyfile(base48 / p["image"], dst_img)
        dst_ref = refs_dir / f"{e['id']}.txt"
        if (base48 / p["reference"]).is_file() and not dst_ref.is_file():
            shutil.copyfile(base48 / p["reference"], dst_ref)
        sp = str(e.get("s3_prefix") or "").strip("/")
        pkey = str(e.get("s3_key") or "").lstrip("/")
        e["s3_key"] = pkey if (not sp or pkey.startswith(sp + "/")) else f"{sp}/{Path(pkey).name}"
        e["s3_prefix"] = sp
        e["page_jpeg_key"] = f"{sp}/pages/page-{int(e['page_no']):04d}.jpg" if sp else ""
        e["image"] = f"images/{e['id']}.jpg"
        e["reference"] = f"references/{e['id']}.txt"
        e["image_s3_key"] = f"eval/ocr_stratified_1000/images/{e['id']}.jpg"
        e["reference_s3_key"] = f"eval/ocr_stratified_1000/references/{e['id']}.txt"
        e["image_sha256"] = hashlib.sha256(dst_img.read_bytes()).hexdigest()
        pages.append(e)

    have_by_lang = Counter(p["lang"] for p in pages)
    used_books = {p["book_id"] for p in pages}
    picked_keys = {(p["book_id"], int(p["page_no"])) for p in pages}

    pools: dict[tuple, list[dict]] = defaultdict(list)
    all_by_lang: dict[str, list[dict]] = defaultdict(list)
    for r in con.execute(
        "SELECT lang, book_id, title, author, fann, century, page_count, content_source, s3_prefix, original_key, "
        "original_size, page_aligned, source FROM library "
        "WHERE page_count >= 20 AND content_source IN ('vlm_ocr','pdftotext') "
        "AND lang IN ('ur','ar','hi','en') "
        "AND (original_size IS NULL OR original_size <= ?) "
        "AND (content_source != 'pdftotext' OR COALESCE(page_aligned,0)=1)",
        (page_render.MAX_PDF_MB * 1024 * 1024,),
    ):
        d = dict(r)
        cat = "raster_only" if d["content_source"] == "vlm_ocr" else "text_image"
        era = era_for_century(d.get("century"))
        pools[(d["lang"], cat, era)].append(d)
        all_by_lang[d["lang"]].append(d)
    con.close()

    for k in list(pools):
        rng.shuffle(pools[k])
    for l in LANGS:
        rng.shuffle(all_by_lang[l])

    lang_total = allocate(args.target, [(l, 1.0) for l in LANGS])
    for lang in LANGS:
        need_l = max(0, lang_total[lang] - have_by_lang[lang])
        cat_alloc = allocate(need_l, CAT_WEIGHTS)
        desired: list[tuple[str, str, str]] = []
        for cat, ncat in cat_alloc.items():
            era_alloc = allocate(ncat, ERA_WEIGHTS)
            for era, nera in era_alloc.items():
                for role, nrole in allocate(nera, ROLE_WEIGHTS).items():
                    desired.extend([(cat, era, role)] * nrole)
        local_used = set()

        for cat_w, era_w, role_w in desired:
            chosen = None
            for allow_repeat in (False, True):
                pool_list = list(pools.get((lang, cat_w, era_w), ()))
                # Also mix a small slice of other eras of same lang+cat if pool small
                pool_list += rng.sample(pools.get((lang, cat_w, "unclassified"), []), min(80, len(pools.get((lang, cat_w, "unclassified"), []))))
                rng.shuffle(pool_list)
                for c in pool_list:
                    bid = c["book_id"]
                    if not allow_repeat and (bid in local_used or bid in used_books):
                        continue
                    if allow_repeat and bid in local_used and len(local_used) < 40:
                        # still prefer distinct books within this language first
                        continue
                    pno = page_in_role(rng, int(c["page_count"]), role_w)
                    if (bid, pno) in picked_keys:
                        continue
                    chosen = (c, pno)
                    break
                if chosen:
                    break
            if not chosen:
                for c in all_by_lang[lang]:
                    if c["book_id"] in local_used:
                        continue
                    pno = page_in_role(rng, int(c["page_count"]), role_w)
                    if (c["book_id"], pno) not in picked_keys:
                        chosen = (c, pno)
                        break
            if chosen:
                c, pno = chosen
                picked_keys.add((c["book_id"], pno))
                local_used.add(c["book_id"])
                used_books.add(c["book_id"])
                short = hashlib.sha1(f"{c['book_id']}:{pno}:{role_w}".encode()).hexdigest()[:8]
                eid = f"{lang}_{era_w}_{role_w}_{short}"
                sp = str(c.get("s3_prefix") or "").strip("/")
                pkey = str(c.get("original_key") or "").lstrip("/")
                s3_key = pkey if pkey.startswith(sp + "/") else (f"{sp}/{Path(pkey).name}" if sp and pkey else pkey)
                pages.append({
                    "id": eid, "site": "maktaba", "in_48_set": False, "lang": lang,
                    "book_id": c["book_id"], "title": c.get("title") or c["book_id"],
                    "author": c.get("author") or "", "source": c.get("source") or "",
                    "fann": c.get("fann") or "", "century": c.get("century"),
                    "work_era": era_w, "target_era": era_w, "stratum_role": role_w,
                    "category": cat_w,
                    "layout": "front_matter" if role_w == "front_matter" else "other",
                    "content_source": c.get("content_source") or "",
                    "pdf_page": pno, "page_no": pno, "page_count": int(c.get("page_count") or 0),
                    "s3_key": s3_key, "s3_prefix": sp, "original_size": int(c.get("original_size") or 0),
                    "page_jpeg_key": f"{sp}/pages/page-{pno:04d}.jpg" if sp else "",
                    "image_s3_key": f"eval/ocr_stratified_1000/images/{eid}.jpg",
                    "reference_s3_key": f"eval/ocr_stratified_1000/references/{eid}.txt",
                    "image": f"images/{eid}.jpg",
                    "reference": f"references/{eid}.txt",
                })

    # Dedupe ids and cap at target.
    uniq = {}
    for p in pages:
        uniq.setdefault(p["id"], p)
    pages = list(uniq.values())[: args.target]

    valid = prep_many(out, pages, args.workers)
    # Top up from unused pool candidates if any renders failed.
    if len(valid) < args.target:
        shortfall = args.target - len(valid)
        present_ids = {p["id"] for p in valid}
        extra_pool = [c for l in LANGS for c in all_by_lang[l] if (c["book_id"], int(c["page_count"] // 2)) not in picked_keys]
        rng.shuffle(extra_pool)
        extras = []
        for c in extra_pool:
            if len(extras) >= shortfall * 4:
                break
            role_w = rng.choice(("prose", "prose", "front_matter", "end_apparatus"))
            pno = page_in_role(rng, int(c["page_count"]), role_w)
            if (c["book_id"], pno) in picked_keys:
                continue
            picked_keys.add((c["book_id"], pno))
            bid_short = hashlib.sha1(f"{c['book_id']}:{pno}".encode()).hexdigest()[:8]
            eid = f"{c['lang']}_{era_for_century(c.get('century'))}_{role_w}_{bid_short}"
            if eid in present_ids:
                continue
            sp = str(c.get("s3_prefix") or "").strip("/")
            pkey = str(c.get("original_key") or "").lstrip("/")
            extras.append({
                "id": eid, "site": "maktaba", "in_48_set": False, "lang": c["lang"],
                "book_id": c["book_id"], "title": c.get("title") or c["book_id"],
                "author": c.get("author") or "", "source": c.get("source") or "",
                "fann": c.get("fann") or "", "century": c.get("century"),
                "work_era": era_for_century(c.get("century")), "target_era": era_for_century(c.get("century")),
                "stratum_role": role_w, "category": "raster_only" if c["content_source"] == "vlm_ocr" else "text_image",
                "layout": "front_matter" if role_w == "front_matter" else "other",
                "content_source": c.get("content_source") or "", "pdf_page": pno, "page_no": pno,
                "page_count": int(c.get("page_count") or 0), "s3_key": pkey if pkey.startswith(sp + "/") else (f"{sp}/{Path(pkey).name}" if sp and pkey else pkey),
                "s3_prefix": sp, "original_size": int(c.get("original_size") or 0),
                "page_jpeg_key": f"{sp}/pages/page-{pno:04d}.jpg" if sp else "",
                "image_s3_key": f"eval/ocr_stratified_1000/images/{eid}.jpg",
                "reference_s3_key": f"eval/ocr_stratified_1000/references/{eid}.txt",
                "image": f"images/{eid}.jpg", "reference": f"references/{eid}.txt",
            })
        added = prep_many(out, extras, args.workers)
        for p in added:
            if len(valid) >= args.target:
                break
            if p["id"] not in present_ids:
                valid.append(p)
                present_ids.add(p["id"])

    pages = valid[: args.target]
    for p in pages:
        p["image_sha256"] = hashlib.sha256((out / p["image"]).read_bytes()).hexdigest()

    manifest = {
        "name": "maktaba-ocr-stratified-1000-v1",
        "version": 1,
        "seed": args.seed,
        "target_size": args.target,
        "size": len(pages),
        "superset_of": "maktaba-ocr-stratified-48-v1 (48 pages included; references reused)",
        "strategy": (
            "1,000-page stratified sample: 250 per language (ur, ar, hi, en); work_era weighted "
            "early_h1_6 15% / classical_h7_10 20% / later_h11_15 25% / unclassified 40% (redistributed within "
            "language where historical eras are sparse); stratum_role prose 50% / front_matter 25% / "
            "end_apparatus 25%; category raster_only (vlm_ocr) 75% / text_image (pdftotext page-aligned) 25%. "
            "Original PDF refs via s3_key + s3_prefix; canonical page JPEG refs via image_s3_key with image_sha256; "
            "Opus 5.6 references in reference (.txt, also at reference_s3_key) with reference_sha256."
        ),
        "teacher_model": "claude-opus-5-6",
        "images_s3_prefix": "s3://usmanghani-agentfs/eval/ocr_stratified_1000/images/",
        "references_s3_prefix": "s3://usmanghani-agentfs/eval/ocr_stratified_1000/references/",
        "pages": pages,
    }
    keep_images = {p["image"] for p in pages}
    unused_dir = out / "_unused_images"
    for f in images_dir.glob("*.jpg"):
        if f"images/{f.name}" not in keep_images:
            unused_dir.mkdir(exist_ok=True)
            shutil.move(str(f), str(unused_dir / f.name))

    write_json_atomic(manifest_path, manifest)
    by_lang = Counter(p["lang"] for p in pages)
    print(json.dumps({
        "manifest": str(manifest_path), "pages": len(pages),
        "distinct_books": len({p["book_id"] for p in pages}), "by_lang": dict(by_lang),
    }, indent=2), flush=True)
    rc = 0 if (len(pages) == args.target and all(by_lang.get(l) == args.target // len(LANGS) for l in LANGS)) else 1
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(rc)


if __name__ == "__main__":
    main()
