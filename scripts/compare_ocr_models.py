#!/usr/bin/env python3
"""Compare OCR models on whole-page and 4-strip recipes against teacher references.

Handles Gemini's mandatory-reasoning constraint (`reasoning_effort="low"` for Gemini,
`"none"` for DeepSeek) and never pins MAKTABA_OCR_PROVIDER for non-DeepInfra models.
Caches each (model, variant, page) result so re-runs are incremental.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import benchmark_ocr  # noqa: E402
from maktaba import page_parser  # noqa: E402


def reasoning_effort_for(model: str) -> str:
    if model.startswith("deepseek/"):
        return "none"
    return "low"


def run_page(model: str, variant: str, image_path: Path) -> dict:
    re_eff = reasoning_effort_for(model)
    if variant == "whole":
        res = page_parser.parse_image(
            image_path, model=model, max_tokens=16384, timeout=120.0, max_attempts=2,
            reasoning_effort=re_eff,
        )
    elif variant == "strips4":
        res = page_parser.parse_page_strips(
            image_path, strips=4, scale=2.0, model=model, max_tokens=16384,
            timeout=60.0, max_attempts=2, reasoning_effort=re_eff,
        )
    else:
        raise ValueError(f"unknown variant {variant}")
    u = res.get("usage") or {}
    return {
        "text": res.get("text") or "",
        "cost": float(u.get("cost") or 0.0),
        "latency_s": float(res.get("latency_s") or 0.0),
        "prompt_tokens": int(u.get("prompt_tokens") or 0),
        "completion_tokens": int(u.get("completion_tokens") or 0),
    }


def summarize(rows: list[dict], key: str) -> dict:
    groups = defaultdict(list)
    for r in rows:
        groups[str(r.get(key) or "unknown")].append(r)
    out = {}
    for g, items in sorted(groups.items()):
        n = len(items)
        out[g] = {
            "pages": n,
            "mean_cer": round(sum(i["cer"] for i in items) / n, 4),
            "mean_wer": round(sum(i["wer"] for i in items) / n, 4),
            "failed": sum(1 for i in items if i["failed"]),
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(ROOT / "eval" / "ocr_stratified" / "manifest.json"))
    ap.add_argument("--models", default="deepseek/deepseek-v4.1-flash-1017,google/gemini-3.5-flash-lite,google/gemini-3.8-flash")
    ap.add_argument("--variants", default="whole,strips4")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--max-spend", type=float, default=8.0)
    ap.add_argument("--out", default="")
    ap.add_argument("--limit", type=int, default=0, help="Optional subset size (first N pages) for quick checks")
    args = ap.parse_args()

    # Do not route Gemini calls through DeepInfra pinning left in env.
    os.environ.pop("MAKTABA_OCR_PROVIDER", None)

    manifest_path = Path(args.manifest)
    base = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pages = [p for p in manifest["pages"] if (base / p["reference"]).is_file()]
    if args.limit > 0:
        pages = pages[: args.limit]

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    variants = [v.strip() for v in args.variants.split(",") if v.strip()]
    out_root = Path(args.out) if args.out else (base / "results" / "model_compare")
    out_root.mkdir(parents=True, exist_ok=True)

    jobs = []
    for m in models:
        mslug = m.replace("/", "__")
        for v in variants:
            (out_root / mslug / v).mkdir(parents=True, exist_ok=True)
            for p in pages:
                cache = out_root / mslug / v / f"{p['id']}.json"
                if not cache.is_file():
                    jobs.append((m, v, p, cache))

    print(f"Comparing {len(models)} models x {len(variants)} variants on {len(pages)} pages; {len(jobs)} uncached page runs", flush=True)
    import threading
    guard = {"spent": 0.0, "lock": threading.Lock(), "done": 0}

    def work(m, v, p, cache):
        with guard["lock"]:
            if guard["spent"] >= args.max_spend:
                return m, v, p, {"failed": True, "error": "spend_cap_reached", "text": "", "cost": 0.0, "latency_s": 0.0}
        try:
            r = run_page(m, v, base / p["image"])
            rec = {**r, "failed": False, "error": ""}
            (cache.parent / f"{p['id']}.txt").write_text(r["text"], encoding="utf-8")
        except Exception as exc:
            rec = {"text": "", "cost": 0.0, "latency_s": 0.0, "failed": True, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        cache.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        with guard["lock"]:
            guard["spent"] += float(rec.get("cost") or 0.0)
            guard["done"] += 1
            if guard["done"] % 16 == 0 or guard["done"] == len(jobs):
                print(f"completed {guard['done']}/{len(jobs)} page runs, tracked spend ${guard['spent']:.3f}", flush=True)
        return m, v, p, rec

    if jobs:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            futs = [ex.submit(work, m, v, p, c) for m, v, p, c in jobs]
            for f in as_completed(futs):
                f.result()

    summary_variants: dict[str, dict] = {}
    per_page: dict[str, dict] = {}
    for m in models:
        mslug = m.replace("/", "__")
        for v in variants:
            rows = []
            for p in pages:
                cache = out_root / mslug / v / f"{p['id']}.json"
                if not cache.is_file():
                    continue
                rec = json.loads(cache.read_text(encoding="utf-8"))
                ref = (base / p["reference"]).read_text(encoding="utf-8")
                if rec["failed"]:
                    cer, wer = 1.0, 1.0
                else:
                    sc = benchmark_ocr.score_pair(ref, rec.get("text") or "")
                    cer, wer = float(sc["cer"]), float(sc["wer"])
                rrow = {
                    "id": p["id"], "lang": p.get("lang"), "work_era": p.get("work_era"),
                    "category": p.get("category"), "cer": cer, "wer": wer,
                    "failed": bool(rec["failed"]), "cost": rec.get("cost", 0.0),
                    "latency_s": rec.get("latency_s", 0.0),
                }
                rows.append(rrow)
                per_page.setdefault(p["id"], {})[f"{m}:{v}"] = round(cer, 4)
            n = len(rows) or 1
            lats = sorted(r["latency_s"] for r in rows) or [0.0]
            summary_variants[f"{m} | {v}"] = {
                "pages": len(rows),
                "mean_cer": round(sum(r["cer"] for r in rows) / n, 4) if rows else None,
                "mean_wer": round(sum(r["wer"] for r in rows) / n, 4) if rows else None,
                "failed_pages": sum(1 for r in rows if r["failed"]),
                "mean_latency_s": round(sum(r["latency_s"] for r in rows) / n, 2),
                "median_latency_s": round(lats[len(lats) // 2], 2),
                "mean_cost_per_page_usd": round(sum(r["cost"] for r in rows) / n, 5) if rows else None,
                "total_cost_usd": round(sum(r["cost"] for r in rows), 4),
                "by_lang": summarize(rows, "lang"),
            }

    summary = {
        "evaluated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "manifest": str(manifest_path),
        "pages": len(pages),
        "params": {"max_tokens": 16384, "reasoning_effort": "none for DeepSeek, low for Gemini"},
        "tracked_spend_this_run_usd": round(guard["spent"], 4),
        "variants": summary_variants,
        "per_page": per_page,
    }
    (out_root / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md = [
        f"# OCR model comparison on `{manifest.get('name')}` ({len(pages)} pages)",
        "",
        f"Teacher: `{manifest.get('teacher_model')}` · max_tokens 16384 · DeepSeek `reasoning_effort=none`, Gemini `reasoning_effort=low`.",
        "",
        "| Model | Recipe | Pages | Mean CER | Mean WER | Failed | Mean s/page | $/page | ar CER | ur CER | hi CER | en CER |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for key, s in summary_variants.items():
        mname, vname = key.split(" | ")
        bl = s.get("by_lang", {})
        md.append(
            f"| `{mname}` | {vname} | {s['pages']} | {s['mean_cer']} | {s['mean_wer']} | {s['failed_pages']} | "
            f"{s['mean_latency_s']} | ${s['mean_cost_per_page_usd']} | "
            f"{bl.get('ar', {}).get('mean_cer')} | {bl.get('ur', {}).get('mean_cer')} | "
            f"{bl.get('hi', {}).get('mean_cer')} | {bl.get('en', {}).get('mean_cer')} |"
        )
    (out_root / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
