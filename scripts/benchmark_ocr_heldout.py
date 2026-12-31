#!/usr/bin/env python3
"""Held-out validation of OCR recipes for DeepSeek Flash 1017 against teacher references.

Compares:
  * baseline: whole page, default SYSTEM_PROMPT, reasoning_effort=none, max_tokens=16384
  * strips4x2_psys: parse_page_strips (4 strips at 2x Lanczos) + STRIP_OCR_SYSTEM_PROMPT,
    reasoning_effort=none, max_tokens=16384

Usage:
    python3 scripts/benchmark_ocr_heldout.py --manifest eval/ocr_stratified/manifest.json --max-spend 4.0
"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
import threading
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import benchmark_ocr  # noqa: E402
from maktaba import page_parser  # noqa: E402

STUDENT_MODEL = "deepseek/deepseek-v4.1-flash-1017"
# 1017 list pricing per 1M tokens ($0.04 input, $0.30 output) when provider omits cost.
PROMPT_PRICE = 0.04 / 1_000_000
COMPLETION_PRICE = 0.30 / 1_000_000


class SpendGuard:
    def __init__(self, max_spend: float) -> None:
        self.max_spend = float(max_spend)
        self.lock = threading.Lock()
        self.spent = 0.0

    def add(self, cost: float) -> bool:
        with self.lock:
            self.spent += float(cost or 0.0)
            return self.spent >= self.max_spend

    def check(self) -> bool:
        with self.lock:
            return self.spent < self.max_spend


def run_one(variant: str, image_path: Path) -> dict:
    if variant == "baseline":
        res = page_parser.parse_image(
            image_path, model=STUDENT_MODEL, max_tokens=16384, timeout=180.0, max_attempts=2,
            reasoning_effort="none",
        )
    else:
        res = page_parser.parse_page_strips(
            image_path, strips=4, scale=2.0, model=STUDENT_MODEL, max_tokens=16384,
            timeout=180.0, max_attempts=2, reasoning_effort="none",
        )
    u = res.get("usage") or {}
    cost = float(u.get("cost") or 0.0)
    if cost <= 0:
        cost = int(u.get("prompt_tokens") or 0) * PROMPT_PRICE + int(u.get("completion_tokens") or 0) * COMPLETION_PRICE
    return {
        "text": res.get("text") or "",
        "cost": cost,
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
    ap.add_argument("--max-spend", type=float, default=4.0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out-json", default="")
    ap.add_argument("--out-md", default="")
    args = ap.parse_args()

    from concurrent.futures import ThreadPoolExecutor, as_completed

    mpath = Path(args.manifest)
    base = mpath.parent
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    pages = [p for p in manifest.get("pages", []) if (base / p["reference"]).is_file()]
    out_dir = base / "results" / "outputs"
    for variant in ("baseline", "strips4x2_psys"):
        (out_dir / variant).mkdir(parents=True, exist_ok=True)
    out_json = Path(args.out_json) if args.out_json else base / "results" / "heldout_1017.json"
    out_md = Path(args.out_md) if args.out_md else base / "results" / "heldout_1017.md"

    guard = SpendGuard(args.max_spend)
    tasks = [(v, p) for p in pages for v in ("baseline", "strips4x2_psys")]
    results: dict[str, list[dict]] = {"baseline": [], "strips4x2_psys": []}
    by_page: dict[str, dict] = {}

    def job(variant: str, p: dict):
        if not guard.check():
            return variant, p, None, "skipped_spend_cap"
        cache_out = out_dir / variant / f"{p['id']}.json"
        if cache_out.is_file():
            cached = json.loads(cache_out.read_text(encoding="utf-8"))
            guard.add(float((cached.get("rec") or {}).get("cost") or 0.0))
            return variant, p, cached, None
        try:
            r = run_one(variant, base / p["image"])
            guard.add(r["cost"])
            rec = {
                "id": p["id"], "lang": p.get("lang"), "work_era": p.get("work_era"),
                "stratum_role": p.get("stratum_role"), "category": p.get("category"),
                "cost": r["cost"], "latency_s": r["latency_s"], "failed": False, "error": "",
                "prompt_tokens": r["prompt_tokens"], "completion_tokens": r["completion_tokens"],
            }
            (base / "results" / "outputs" / variant / f"{p['id']}.txt").write_text(r["text"], encoding="utf-8")
            cache_out.write_text(json.dumps({"text": r["text"], "rec": rec}, ensure_ascii=False), encoding="utf-8")
            return variant, p, {"text": r["text"], "rec": rec}, None
        except Exception as exc:
            rec = {
                "id": p["id"], "lang": p.get("lang"), "work_era": p.get("work_era"),
                "stratum_role": p.get("stratum_role"), "category": p.get("category"),
                "cost": 0.0, "latency_s": 0.0, "failed": True, "error": str(exc)[:300],
            }
            cache_out.write_text(json.dumps({"text": "", "rec": rec, "error": rec["error"]}, ensure_ascii=False), encoding="utf-8")
            return variant, p, {"text": "", "rec": rec}, rec["error"]

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = [ex.submit(job, v, p) for v, p in tasks]
        done_count = 0
        for fut in as_completed(futs):
            variant, p, data, err = fut.result()
            if data is not None:
                text = data["text"]
                rec = dict(data["rec"])
                ref = (base / p["reference"]).read_text(encoding="utf-8")
                if rec["failed"]:
                    rec["cer"], rec["wer"] = 1.0, 1.0
                else:
                    sc = benchmark_ocr.score_pair(ref, text)
                    rec["cer"], rec["wer"] = float(sc["cer"]), float(sc["wer"])
                results[variant].append(rec)
                by_page.setdefault(p["id"], {})[variant] = {
                    "cer": round(rec["cer"], 4), "wer": round(rec["wer"], 4), "failed": rec["failed"],
                }
            done_count += 1
            if done_count % 8 == 0:
                print(f"completed {done_count}/{len(tasks)} calls, tracked spend ${guard.spent:.3f}", flush=True)

    # Summaries over pages scored (exclude pages not reached due to spend cap only if missing entirely).
    summary_variants = {}
    for v in ("baseline", "strips4x2_psys"):
        rows = results[v]
        n = len(rows) or 1
        summary_variants[v] = {
            "pages": len(rows),
            "mean_cer": round(sum(r["cer"] for r in rows) / n, 4) if rows else None,
            "mean_wer": round(sum(r["wer"] for r in rows) / n, 4) if rows else None,
            "failed_pages": sum(1 for r in rows if r["failed"]),
            "total_cost_usd": round(sum(r["cost"] for r in rows), 4),
            "mean_cost_per_page_usd": round(sum(r["cost"] for r in rows) / n, 5) if rows else None,
            "by_lang": summarize(rows, "lang"),
            "by_work_era": summarize(rows, "work_era"),
            "by_role": summarize(rows, "stratum_role"),
        }

    # Paired comparison on pages scored by both.
    both = [pid for pid, d in by_page.items() if len(d) == 2]
    wins = sum(1 for pid in both if by_page[pid]["strips4x2_psys"]["cer"] < by_page[pid]["baseline"]["cer"] - 1e-4)
    losses = sum(1 for pid in both if by_page[pid]["strips4x2_psys"]["cer"] > by_page[pid]["baseline"]["cer"] + 1e-4)
    b_cer = summary_variants["baseline"]["mean_cer"]
    s_cer = summary_variants["strips4x2_psys"]["mean_cer"]
    rel = round((b_cer - s_cer) / b_cer * 100, 1) if (b_cer and s_cer is not None and b_cer > 0) else None

    summary = {
        "evaluated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "manifest": str(mpath),
        "student_model": STUDENT_MODEL,
        "teacher_model": manifest.get("teacher_model"),
        "params": {"temperature": 0, "max_tokens": 16384, "reasoning_effort": "none"},
        "tracked_spend_usd": round(guard.spent, 4),
        "spend_cap_usd": args.max_spend,
        "paired_pages": len(both),
        "strips_wins_cer": wins,
        "strips_losses_cer": losses,
        "cer_relative_reduction_pct": rel,
        "variants": summary_variants,
        "per_page": by_page,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    md = [
        f"# Held-out OCR validation on `{manifest.get('name')}`",
        "",
        f"Model under test: **`{STUDENT_MODEL}`** · teacher references: **`{manifest.get('teacher_model')}`** · max_tokens 16384, `reasoning_effort=none`.",
        "",
        "## Overall",
        "",
        "| Variant | Pages | Mean CER | Mean WER | Failed pages | Cost/page | Total cost |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for v, s in summary_variants.items():
        md.append(f"| `{v}` | {s['pages']} | {s['mean_cer']} | {s['mean_wer']} | {s['failed_pages']} | ${s['mean_cost_per_page_usd']} | ${s['total_cost_usd']} |")
    md.extend([
        "",
        f"Paired pages: {len(both)} · strips wins/losses on CER: **{wins}/{losses}** · relative mean CER reduction: **{rel}%**.",
        "",
        "## By language (mean CER)",
        "",
        "| Group | Baseline | 4-strip + prompt |",
        "|---|---:|---:|",
    ])
    for lang, row in summary_variants["baseline"]["by_lang"].items():
        s2 = summary_variants["strips4x2_psys"]["by_lang"].get(lang, {})
        md.append(f"| lang `{lang}` | {row['mean_cer']} | {s2.get('mean_cer')} |")
    for era, row in summary_variants["baseline"]["by_work_era"].items():
        s2 = summary_variants["strips4x2_psys"]["by_work_era"].get(era, {})
        md.append(f"| era `{era}` | {row['mean_cer']} | {s2.get('mean_cer')} |")
    for role, row in summary_variants["baseline"]["by_role"].items():
        s2 = summary_variants["strips4x2_psys"]["by_role"].get(role, {})
        md.append(f"| role `{role}` | {row['mean_cer']} | {s2.get('mean_cer')} |")
    out_md.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "per_page"}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
