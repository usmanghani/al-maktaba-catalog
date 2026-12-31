#!/usr/bin/env python3
"""Fetch canonical page JPEGs for an eval manifest from S3 (verifying SHA-256).

Usage:
  python3 scripts/fetch_eval_images.py --manifest eval/ocr_stratified_1000/manifest.json
  python3 scripts/fetch_eval_images.py --manifest ... --limit 200   # first 200 missing only
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

BUCKET = "usmanghani-agentfs"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(Path(__file__).resolve().parents[1] / "eval" / "ocr_stratified_1000" / "manifest.json"))
    ap.add_argument("--bucket", default=BUCKET)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    base = Path(args.manifest).resolve().parent
    import json
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    missing = []
    for p in manifest.get("pages", []):
        dst = base / p["image"]
        if dst.is_file() and dst.stat().st_size > 1000:
            if not p.get("image_sha256") or hashlib.sha256(dst.read_bytes()).hexdigest() == p["image_sha256"]:
                continue
        missing.append(p)
    if args.limit > 0:
        missing = missing[: args.limit]
    print(f"{len(missing)} images to fetch from s3://{args.bucket}", flush=True)

    def fetch(p):
        dst = base / p["image"]
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(f".{dst.name}.part")
        r = subprocess.run(
            ["aws", "s3", "cp", f"s3://{args.bucket}/{p['image_s3_key']}", str(tmp), "--only-show-errors"],
            capture_output=True, text=True, timeout=180,
        )
        if r.returncode != 0:
            tmp.unlink(missing_ok=True)
            return p["id"], False, r.stderr[:160]
        raw = tmp.read_bytes()
        if p.get("image_sha256") and hashlib.sha256(raw).hexdigest() != p["image_sha256"]:
            tmp.unlink(missing_ok=True)
            return p["id"], False, "sha256 mismatch"
        tmp.replace(dst)
        return p["id"], True, ""

    ok = 0
    fails = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = [ex.submit(fetch, p) for p in missing]
        for i, f in enumerate(as_completed(futs), 1):
            pid, success, err = f.result()
            if success:
                ok += 1
            else:
                fails.append((pid, err))
            if i % 50 == 0 or i == len(missing):
                print(f"fetched {i}/{len(missing)} (ok={ok}, fail={len(fails)})", flush=True)
    for f in fails[:10]:
        print("FAIL", f, flush=True)
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
