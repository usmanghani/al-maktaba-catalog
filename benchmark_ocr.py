#!/usr/bin/env python3
"""Benchmark OCR/VLM page parsers on the committed eval set.

Reads eval/ocr_benchmark/manifest.json (page images + reference texts + S3 refs),
calls models through maktaba.page_parser.parse_image, computes normalized CER/WER
+ latency + OpenRouter cost per page, and reports the price/performance Pareto
frontier and top-two recommendation.

Requires an OpenRouter key (OPENROUTER_API_KEY or /data/maktaba/secrets/openrouter.key).
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import statistics
import subprocess
import sys
import time
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from maktaba.page_parser import check_ocr_config, parse_image, rasterize_pdf

ROOT = Path(__file__).resolve().parent
DEFAULT_EVAL_DIR = ROOT / "eval" / "ocr_benchmark"
FALLBACK_PRICES = {
    "qwen/qwen3-vl-30b-a3b-instruct": {"prompt": 0.15, "completion": 0.60},
    "qwen/qwen3-vl-235b-a22b-instruct": {"prompt": 0.21, "completion": 1.90},
    "deepseek/deepseek-v4.1-flash-1214": {"prompt": 0.034, "completion": 0.60},
    "deepseek/deepseek-v4.1-flash-1214:batch": {"prompt": 0.045, "completion": 0.191},
    "deepseek/deepseek-v4.1-flash-1017": {"prompt": 0.098, "completion": 0.294},
    "deepseek/deepseek-v4.1-flash-1017:batch": {"prompt": 0.035, "completion": 0.149},
    "deepseek/deepseek-v4-flash-vision-exp": {"prompt": 0.2156, "completion": 0.6468},
}


def normalize_for_metrics(text: str) -> Tuple[str, List[str], str]:
    """Normalize OCR/reference text and return (compact_chars, words, display_text)."""
    text = unicodedata.normalize("NFKC", text or "")
    # Drop controls/bidi embeddings (category C*).
    text = "".join(ch for ch in text if ch in "\n\t " or unicodedata.category(ch)[0] != "C")
    # Remove Arabic diacritics + tatweel for CER/WER; Devanagari marks remain (category M).
    text = re.sub(r"[\u064b-\u065f\u0670\u06d6-\u06ed\u0640]", "", text)
    text = text.casefold()
    chars: List[str] = []
    words: List[str] = []
    cur: List[str] = []
    for ch in text:
        if unicodedata.category(ch)[0] in ("L", "N", "M"):
            chars.append(ch)
            cur.append(ch)
        elif cur:
            words.append("".join(cur))
            cur = []
    if cur:
        words.append("".join(cur))
    return "".join(chars), words, text


def _ratio(a: Any, b: Any) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def score_pair(reference: str, hypothesis: str) -> Dict[str, Any]:
    ref_chars, ref_words, _ = normalize_for_metrics(reference)
    hyp_chars, hyp_words, _ = normalize_for_metrics(hypothesis)
    cer = 1.0 - _ratio(ref_chars, hyp_chars)
    wer = 1.0 - _ratio(ref_words, hyp_words)
    return {
        "cer": round(cer, 4),
        "wer": round(wer, 4),
        "ref_chars": len(ref_chars),
        "hyp_chars": len(hyp_chars),
        "ref_words": len(ref_words),
        "hyp_words": len(hyp_words),
    }


def fetch_openrouter_prices(model_ids: List[str]) -> Dict[str, Dict[str, float]]:
    """Return per-million-token prices from the public OpenRouter models API."""
    out: Dict[str, Dict[str, float]] = {}
    try:
        req = urllib.request.Request("https://openrouter.ai/api/v1/models", headers={"User-Agent": "MaktabaOCRBenchmark/1.0"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for m in data.get("data", []):
            if m.get("id") in model_ids:
                p = m.get("pricing") or {}
                try:
                    out[m["id"]] = {
                        "prompt": float(p.get("prompt") or 0) * 1_000_000,
                        "completion": float(p.get("completion") or 0) * 1_000_000,
                    }
                except Exception:
                    continue
    except Exception:
        pass
    for mid in model_ids:
        if mid not in out and mid in FALLBACK_PRICES:
            out[mid] = dict(FALLBACK_PRICES[mid])
    return out


def cost_usd(usage: Optional[Dict[str, Any]], price: Optional[Dict[str, float]]) -> Optional[float]:
    if not usage or not price:
        return None
    prompt_tokens = usage.get("prompt_tokens") or usage.get("input_tokens") or 0
    completion_tokens = usage.get("completion_tokens") or usage.get("output_tokens") or 0
    return prompt_tokens * price["prompt"] / 1_000_000.0 + completion_tokens * price["completion"] / 1_000_000.0


def pareto_frontier(models: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    feasible = [m for m in models if m.get("errors", 0) == 0 and m.get("mean_cer") is not None and m.get("avg_cost_per_page") is not None]
    frontier = []
    for m in feasible:
        dominated = False
        for o in feasible:
            if o is m:
                continue
            no_worse = (o["avg_cost_per_page"] <= m["avg_cost_per_page"] and o["mean_cer"] <= m["mean_cer"])
            strictly_better = (o["avg_cost_per_page"] < m["avg_cost_per_page"] or o["mean_cer"] < m["mean_cer"])
            if no_worse and strictly_better:
                dominated = True
                break
        if not dominated:
            frontier.append(m)
    return sorted(frontier, key=lambda x: (x["avg_cost_per_page"], x["mean_cer"]))


def pick_top_two(models: List[Dict[str, Any]]) -> Dict[str, Any]:
    feasible = [m for m in models if m.get("errors", 0) == 0 and m.get("mean_cer") is not None]
    if not feasible:
        return {"top_two": [], "reason": "no successful model runs"}
    ranked = sorted(feasible, key=lambda x: (x["mean_cer"], x.get("avg_cost_per_page") or 0))
    frontier = pareto_frontier(models)
    quality = ranked[0]
    picks = [quality]
    if frontier:
        cheapest = sorted(frontier, key=lambda x: (x.get("avg_cost_per_page") or 0, x["mean_cer"]))[0]
        if cheapest["model"] != quality["model"]:
            picks.append(cheapest)
    if len(picks) < 2:
        for m in ranked:
            if m["model"] not in {p["model"] for p in picks}:
                picks.append(m)
                break
    return {
        "top_two": [p["model"] for p in picks],
        "quality_leader": quality["model"],
        "pareto_cheapest": picks[1]["model"] if len(picks) > 1 else None,
        "pareto_frontier": [m["model"] for m in frontier],
    }


def materialize_missing_images(eval_dir: Path, manifest: Dict[str, Any]) -> None:
    for page in manifest["pages"]:
        img_path = eval_dir / page["image"]
        if img_path.is_file():
            continue
        pdf_path = Path("/data/agentfs") / page["s3_key"]
        tmp_pdf = None
        if not pdf_path.is_file():
            tmp_pdf = eval_dir.parent / f".{page['id']}.pdf"
            tmp_pdf.parent.mkdir(parents=True, exist_ok=True)
            cmd = ["aws", "--profile", "agentfs-s3", "s3api", "get-object",
                   "--bucket", page.get("s3_bucket", "usmanghani-agentfs"),
                   "--key", page["s3_key"], str(tmp_pdf)]
            subprocess.run(cmd, check=True, capture_output=True)
            pdf_path = tmp_pdf
        tmp_dir = eval_dir / ".materialize-tmp"
        tmp_dir.mkdir(exist_ok=True)
        pages = rasterize_pdf(pdf_path, tmp_dir, dpi=150, max_dim=1400, jpeg_quality=80,
                              first_page=page["pdf_page"], last_page=page["pdf_page"])
        if not pages:
            raise RuntimeError(f"could not render page {page['pdf_page']} from {pdf_path}")
        pages[0].replace(img_path)
        if tmp_pdf and tmp_pdf.exists():
            tmp_pdf.unlink()


def run_benchmark(
    eval_dir: Path,
    models: List[str],
    backend: str = "openrouter",
    base_url: Optional[str] = None,
    workers: int = 2,
    max_tokens: int = 4096,
    timeout: float = 120.0,
    max_attempts: int = 3,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    manifest = json.loads((eval_dir / "manifest.json").read_text(encoding="utf-8"))
    pages = manifest["pages"][:limit] if limit else manifest["pages"]
    prices = fetch_openrouter_prices(models)
    jobs = []
    for model in models:
        for page in pages:
            image_path = eval_dir / page["image"]
            ref_path = eval_dir / page["reference"]
            ref_text = ref_path.read_text(encoding="utf-8")
            jobs.append((model, page, image_path, ref_text))

    results_by_model: Dict[str, List[Dict[str, Any]]] = {m: [] for m in models}

    def run_one(job):
        model, page, image_path, ref_text = job
        t0 = time.time()
        try:
            res = parse_image(
                image_path, model=model, backend=backend, base_url=base_url,
                max_tokens=max_tokens, timeout=timeout, max_attempts=max_attempts,
            )
            metrics = score_pair(ref_text, res["text"])
            c = cost_usd(res.get("usage"), prices.get(model))
            return model, {
                "page_id": page["id"], "lang": page["lang"], "reference_quality": page["reference_quality"],
                "ok": True, "cer": metrics["cer"], "wer": metrics["wer"],
                "latency_s": res.get("latency_s"), "usage": res.get("usage"), "cost_usd": c,
                "hypothesis": res.get("text", ""),
            }
        except Exception as exc:
            return model, {
                "page_id": page["id"], "lang": page["lang"], "reference_quality": page["reference_quality"],
                "ok": False, "error": f"{type(exc).__name__}: {exc}", "wall_s": round(time.time() - t0, 3),
            }

    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        for model, row in pool.map(run_one, jobs):
            results_by_model[model].append(row)

    summary_models: List[Dict[str, Any]] = []
    for model in models:
        rows = results_by_model[model]
        ok = [r for r in rows if r.get("ok")]
        errors = [r for r in rows if not r.get("ok")]
        costs = [r["cost_usd"] for r in ok if r.get("cost_usd") is not None]
        latencies = [r["latency_s"] for r in ok if r.get("latency_s") is not None]
        per_lang: Dict[str, Dict[str, Any]] = {}
        for lang in sorted({r["lang"] for r in rows}):
            lrows = [r for r in ok if r["lang"] == lang]
            if lrows:
                per_lang[lang] = {
                    "count": len(lrows),
                    "mean_cer": round(statistics.mean(r["cer"] for r in lrows), 4),
                    "mean_wer": round(statistics.mean(r["wer"] for r in lrows), 4),
                }
        summary_models.append({
            "model": model,
            "price_per_million": prices.get(model),
            "pages_ok": len(ok),
            "errors": len(errors),
            "mean_cer": round(statistics.mean(r["cer"] for r in ok), 4) if ok else None,
            "mean_wer": round(statistics.mean(r["wer"] for r in ok), 4) if ok else None,
            "avg_cost_per_page": round(sum(costs) / len(costs), 6) if costs else None,
            "total_cost_usd": round(sum(costs), 6) if costs else None,
            "latency_p50_s": round(statistics.median(latencies), 3) if latencies else None,
            "latency_p95_s": round(sorted(latencies)[min(len(latencies) - 1, max(0, int(len(latencies) * 0.95) - 1))], 3) if latencies else None,
            "per_lang": per_lang,
            "results": rows,
        })
    selection = pick_top_two(summary_models)
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "eval_set": manifest.get("name"),
        "eval_dir": str(eval_dir),
        "backend": backend,
        "models": summary_models,
        "pareto_frontier": selection.get("pareto_frontier"),
        "selection": selection,
    }


def render_markdown(report: Dict[str, Any]) -> str:
    lines = [
        "# OCR benchmark results",
        "",
        f"Generated: {report['generated_at']} · eval: `{report['eval_set']}` · backend: {report['backend']}",
        "",
        "| Model | Pages | Errors | Mean CER ↓ | Mean WER ↓ | Avg $/page | Latency p50 | Latency p95 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for m in report["models"]:
        lines.append(
            f"| `{m['model']}` | {m['pages_ok']} | {m['errors']} | "
            f"{m['mean_cer'] if m['mean_cer'] is not None else '-'} | "
            f"{m['mean_wer'] if m['mean_wer'] is not None else '-'} | "
            f"{m['avg_cost_per_page'] if m['avg_cost_per_page'] is not None else '-'} | "
            f"{m['latency_p50_s'] if m['latency_p50_s'] is not None else '-'} | "
            f"{m['latency_p95_s'] if m['latency_p95_s'] is not None else '-'} |"
        )
    sel = report.get("selection") or {}
    lines += [
        "",
        "## Pareto frontier (cost vs mean CER)",
        "",
        ", ".join(f"`{x}`" for x in (report.get("pareto_frontier") or [])) or "none",
        "",
        "## Top two",
        "",
        ", ".join(f"`{x}`" for x in (sel.get("top_two") or [])) or "none",
        "",
        f"Quality leader: `{sel.get('quality_leader')}` · pareto cheapest: `{sel.get('pareto_cheapest')}`",
        "",
        "## Per-language mean CER",
        "",
        "| Model | ar | en | hi | ur |",
        "|---|---:|---:|---:|---:|",
    ]
    for m in report["models"]:
        pl = m.get("per_lang") or {}
        cells = [str(pl[l]["mean_cer"]) if l in pl else "-" for l in ("ar", "en", "hi", "ur")]
        lines.append(f"| `{m['model']}` | " + " | ".join(cells) + " |")
    lines.append("")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--eval-dir", default=str(DEFAULT_EVAL_DIR))
    parser.add_argument("--models", default="", help="comma-separated OpenRouter model IDs (default: manifest models_under_test)")
    parser.add_argument("--backend", default=os.environ.get("MAKTABA_OCR_BACKEND", "openrouter"))
    parser.add_argument("--base-url", default=os.environ.get("MAKTABA_OCR_BASE_URL"))
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--out-json", default=str(DEFAULT_EVAL_DIR / "results" / "latest.json"))
    parser.add_argument("--out-md", default=str(DEFAULT_EVAL_DIR / "results" / "latest.md"))
    parser.add_argument("--materialize-only", action="store_true")
    args = parser.parse_args(argv)
    eval_dir = Path(args.eval_dir)
    manifest = json.loads((eval_dir / "manifest.json").read_text(encoding="utf-8"))
    materialize_missing_images(eval_dir, manifest)
    if args.materialize_only:
        print(json.dumps({"materialized": len(manifest["pages"]), "eval_dir": str(eval_dir)}))
        return 0

    cfg = check_ocr_config()
    if args.backend == "openrouter" and not cfg.get("ok"):
        print(json.dumps({"error": cfg.get("error"), "hint": "write key to /data/maktaba/secrets/openrouter.key or set OPENROUTER_API_KEY"}, ensure_ascii=False), file=sys.stderr)
        return 2
    manifest = json.loads((eval_dir / "manifest.json").read_text(encoding="utf-8"))
    models = [x.strip() for x in args.models.split(",") if x.strip()] or manifest.get("models_under_test", [])
    report = run_benchmark(
        eval_dir, models, backend=args.backend, base_url=args.base_url, workers=args.workers,
        max_tokens=args.max_tokens, timeout=args.timeout, max_attempts=args.max_attempts, limit=args.limit,
    )
    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    out_md = Path(args.out_md)
    out_md.write_text(render_markdown(report), encoding="utf-8")
    print(render_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
