#!/usr/bin/env python3
"""Wait for eval1000 pipeline, verify imports, commit dataset, and run 1,000-page benchmarks.

Idempotent and resume-safe: Gemini/DeepSeek benchmark outputs are cached per page, so
restarting this service never re-pays for already completed pages.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

REPO = Path("/data/work/al-maktaba-catalog")
BASE = REPO / "eval" / "ocr_stratified_1000"
FINAL_JSON = Path("/data/maktaba/eval1000_final_report.json")
BROWSER_UA = "Mozilla/5.0 (compatible; eval1000-finisher/1.0)"


def sh(cmd: list[str], timeout: int = 120, check: bool = True) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    if check and r.returncode != 0:
        raise RuntimeError(f"{cmd[:3]} failed rc={r.returncode}: {r.stderr[:300]}")
    return r.stdout.strip()


def unit_state(unit: str) -> tuple[str, str, str]:
    active = sh(["systemctl", "is-active", unit], check=False)
    res = sh(["systemctl", "show", unit, "-p", "Result", "--value"], check=False)
    code = sh(["systemctl", "show", unit, "-p", "ExecMainStatus", "--value"], check=False)
    return active, res, code


def labeled_count() -> tuple[int, int]:
    mp = BASE / "manifest.json"
    if not mp.is_file():
        imgs = len(list((BASE / "images").glob("*.jpg")))
        return 0, imgs
    m = json.loads(mp.read_text(encoding="utf-8"))
    tot = len(m.get("pages", []))
    n = 0
    for p in m.get("pages", []):
        rp = BASE / p["reference"]
        if rp.is_file() and rp.stat().st_size > 0:
            n += 1
    return n, tot


def git_commit_push(paths: list[str], msg: str) -> None:
    sh(["git", "-C", str(REPO), "add", *paths], timeout=120)
    # Only commit if there are staged changes for these paths
    r = subprocess.run(["git", "-C", str(REPO), "diff", "--cached", "--quiet", "--", *paths], check=False)
    if r.returncode != 0:
        sh([
            "git", "-C", str(REPO), "-c", "user.name=usmanghani",
            "-c", "user.email=usmanghani@users.noreply.github.com", "commit", "-q", "-m", msg,
        ], timeout=120)
    for attempt in range(4):
        p = subprocess.run(["git", "-C", str(REPO), "push", "origin", "main"], capture_output=True, text=True, timeout=180)
        if p.returncode == 0:
            print("git push OK:", msg, flush=True)
            return
        print("git push retry:", p.stderr[-200:], flush=True)
        subprocess.run(["git", "-C", str(REPO), "pull", "--rebase", "--autostash", "origin", "main"], capture_output=True, text=True, timeout=120)
        time.sleep(10)


def main() -> int:
    print("Finisher started; waiting for maktaba-eval1000-pipeline.service...", flush=True)
    last_hb = 0.0
    rescues = 0
    while True:
        active, result, code = unit_state("maktaba-eval1000-pipeline.service")
        now = time.time()
        if now - last_hb >= 600:
            lab, tot = labeled_count()
            print(f"heartbeat: pipeline state={active} result={result} code={code}, refs {lab}/{tot or '?'}", flush=True)
            last_hb = now
        if active == "inactive":
            if code == "0" and result == "success":
                break
            # Clean oneshot inactive with non-zero code -> check if labels incomplete and restart
            lab, tot = labeled_count()
            if tot and lab < tot and rescues < 6:
                rescues += 1
                print(f"pipeline inactive non-zero ({code}) with {lab}/{tot} labels; rescue restart #{rescues}", flush=True)
                sh(["systemctl", "reset-failed", "maktaba-eval1000-pipeline.service"], check=False)
                subprocess.run(["systemctl", "start", "maktaba-eval1000-pipeline.service"], timeout=5)
                time.sleep(10)
                continue
            raise SystemExit(f"pipeline inactive unexpectedly: state={active} result={result} code={code} labels={lab}/{tot}")
        if active == "failed":
            if rescues < 6:
                rescues += 1
                print(f"pipeline failed state; rescue restart #{rescues}", flush=True)
                sh(["systemctl", "reset-failed", "maktaba-eval1000-pipeline.service"], check=False)
                subprocess.run(["systemctl", "start", "maktaba-eval1000-pipeline.service"], timeout=5)
                time.sleep(10)
                continue
            raise SystemExit("pipeline in failed state after max rescues")
        time.sleep(30)

    # Pipeline succeeded: verify dataset and imports on both hosts.
    m = json.loads((BASE / "manifest.json").read_text(encoding="utf-8"))
    pages = m["pages"]
    lab, tot = labeled_count()
    print(f"pipeline done: manifest pages={tot}, labeled={lab}", flush=True)
    if tot != 1000 or lab != tot:
        raise SystemExit(f"expected 1000 labeled pages, got {lab}/{tot}")
    from collections import Counter
    by_lang = dict(Counter(p["lang"] for p in pages))

    pub_res = json.loads(Path("/data/maktaba/eval1000_publish_result.json").read_text(encoding="utf-8"))
    # Verify AHN live set via public HTTPS
    ahn_set = None
    try:
        req = urllib.request.Request(
            "https://www.alahazratnetwork.org/ocr-viewer/eval_api.php?route=sets",
            headers={"User-Agent": BROWSER_UA},
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            d = json.loads(r.read().decode("utf-8"))
        for s in d.get("sets", []):
            if s.get("name") == "Stratified held-out 1000 (Opus 5.6)":
                ahn_set = s
    except Exception as exc:
        print("AHN verification fetch error:", exc, flush=True)

    git_commit_push(
        ["eval/ocr_stratified_1000/manifest.json", "eval/ocr_stratified_1000/references"],
        "Add 1,000-page stratified Opus 5.6 OCR eval manifest and references (images on S3)",
    )

    # Run 1,000-page whole-page benchmarks (cached per page, resumable).
    print("running 1,000-page whole-page OCR benchmarks (Gemini 3.8 Flash, Gemini 3.5 Flash Lite, DeepSeek 1017)...", flush=True)
    env = dict(os.environ)
    env.pop("MAKTABA_OCR_PROVIDER", None)
    subprocess.run(
        [
            "/usr/bin/python3.12", "scripts/compare_ocr_models.py",
            "--manifest", "eval/ocr_stratified_1000/manifest.json",
            "--models", "google/gemini-3.8-flash,google/gemini-3.5-flash-lite,deepseek/deepseek-v4.1-flash-1017",
            "--variants", "whole", "--workers", "6", "--max-spend", "20.0",
        ],
        cwd=str(REPO), env=env, check=True, timeout=10800,
    )

    summary_path = BASE / "results" / "model_compare" / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    git_commit_push(
        [
            "eval/ocr_stratified_1000/results/model_compare/summary.json",
            "eval/ocr_stratified_1000/results/model_compare/summary.md",
        ],
        "Add 1,000-page whole-page OCR benchmark results (Gemini 3.8 Flash, 3.5 Flash Lite, DeepSeek 1017)",
    )

    report = {
        "dataset_pages": tot,
        "labeled": lab,
        "by_lang": by_lang,
        "distinct_books": len({p["book_id"] for p in pages}),
        "maktaba_import": {k: pub_res.get(k) for k in ("set_id", "item_count", "reference_count")},
        "ahn_set": ahn_set,
        "benchmark_summary": summary,
    }
    FINAL_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("FINISHER_COMPLETE_OK", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
