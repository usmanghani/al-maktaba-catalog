#!/usr/bin/env python3
"""Label an OCR eval manifest using Claude Opus 5.6 via the OMP harness Anthropic OAuth login.

Uses ``claude-opus-5-6`` directly on the Anthropic Messages API with the OAuth
credential stored by OMP in ``~/.omp/agent/agent.db``. Does not spend OpenRouter
credits and records the **server-returned** model string for every page so
teacher provenance cannot be mislabeled.

Run:
    python3 scripts/teacher_opus_eval.py --manifest eval/ocr_stratified/manifest.json
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import sqlite3
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

TEACHER_MODEL = "claude-opus-5-6"

TEACHER_PROMPT = """You are a meticulous human-level OCR transcription teacher. Transcribe this single scanned book page image.

Rules:
1. Verbatim original language and script only. Never translate, transliterate, summarize, modernize spelling, or add commentary, brackets, or labels in the transcription.
2. Preserve line breaks as printed. Include headings, page numbers, footnote markers and footnotes, and the diacritics and digit forms actually printed (harakat, shadda, tanwin, nukta, matras, Arabic-Indic / Extended Arabic-Indic / Devanagari / Latin digits).
3. Reading order: top to bottom. For multi-column passages transcribe one whole column before the next (right column first for Arabic, Urdu, Persian; left first for English/Hindi). After multi-column text, continue with full-width text below it.
4. Tables and contents pages: one printed row per line with tab characters between cells; for two side-by-side table halves, finish the right half before the left.
5. Omit overlaid website URL lines and watermarks stamped on the scan (e.g. www.alahazratnetwork.org, dawateislami.net); keep the book's own printed page numbers.
6. If a word or character is genuinely illegible, make your best reading rather than leaving a placeholder. Output only the plain-text transcription without Markdown fences. If the page is completely blank, output [BLANK]."""


def read_oauth_access_token() -> str:
    db = Path.home() / ".omp" / "agent" / "agent.db"
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        row = con.execute(
            "SELECT data FROM auth_credentials WHERE provider='anthropic' AND credential_type='oauth' LIMIT 1"
        ).fetchone()
    finally:
        con.close()
    if not row:
        raise RuntimeError("No Anthropic OAuth credential found in OMP agent.db; log in to Anthropic in OMP first.")
    data = json.loads(row[0]) if isinstance(row[0], str) else row[0]
    tok = data.get("access") or data.get("access_token")
    if not tok:
        raise RuntimeError("Anthropic OAuth record has no access token")
    return str(tok)


def transcribe_page(image_path: Path, model: str = TEACHER_MODEL, max_tokens: int = 8192, attempts: int = 3) -> dict:
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    last_err = None
    for attempt in range(1, attempts + 1):
        tok = read_oauth_access_token()
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "system": [
                {"type": "text", "text": "You are Claude Code, Anthropic's official CLI for Claude."},
                {"type": "text", "text": TEACHER_PROMPT},
            ],
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}}],
                }
            ],
        }
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages",
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {tok}",
                "anthropic-version": "2023-06-01",
                "anthropic-beta": "oauth-2025-04-20",
                "Content-Type": "application/json",
                "User-Agent": "claude-cli/2.1.0 (external, cli)",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                resp = json.loads(r.read())
            text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text").strip()
            if resp.get("stop_reason") == "max_tokens":
                raise RuntimeError("teacher transcription hit max_tokens")
            if not text:
                raise RuntimeError("teacher returned empty text")
            return {
                "text": text,
                "server_model": resp.get("model") or "",
                "stop_reason": resp.get("stop_reason"),
                "usage": resp.get("usage") or {},
            }
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            last_err = f"HTTP {exc.code}: {detail}"
            if exc.code in (429, 500, 502, 503, 529) and attempt < attempts:
                time.sleep(min(30, 2 ** attempt * 3))
                continue
            raise RuntimeError(last_err) from exc
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            if attempt < attempts:
                time.sleep(min(20, 2 ** attempt * 2))
                continue
    raise RuntimeError(last_err or "teacher failed")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    manifest_path = Path(args.manifest)
    base = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    (base / "references").mkdir(parents=True, exist_ok=True)

    todo = [p for p in manifest.get("pages", []) if args.force or not (base / p["reference"]).is_file()]
    print(f"Pages total: {len(manifest.get('pages', []))}, to label with {TEACHER_MODEL}: {len(todo)}", flush=True)
    errors = []
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(transcribe_page, base / p["image"]): p for p in todo}
        for fut in as_completed(futures):
            p = futures[fut]
            try:
                res = fut.result()
                srv_model = str(res["server_model"])
                if not srv_model.startswith(TEACHER_MODEL):
                    raise RuntimeError(f"unexpected server model {srv_model} (expected {TEACHER_MODEL})")
                ref_path = base / p["reference"]
                ref_path.write_text(res["text"], encoding="utf-8")
                p["reference_model"] = srv_model
                p["reference_source"] = f"Opus 5.6 teacher transcription ({srv_model} via Anthropic OAuth)"
                p["reference_sha256"] = hashlib.sha256(ref_path.read_bytes()).hexdigest()
                p["reference_chars"] = len(res["text"])
                done += 1
                if done % 6 == 0 or done == len(todo):
                    print(f"labelled {done}/{len(todo)}", flush=True)
            except Exception as exc:
                errors.append({"id": p["id"], "error": str(exc)})
                print(f"ERROR {p['id']}: {exc}", flush=True)

    # Record provenance in manifest (all pages that now have references).
    labelled = 0
    for p in manifest.get("pages", []):
        rp = base / p["reference"]
        if rp.is_file():
            labelled += 1
            p.setdefault("reference_model", TEACHER_MODEL)
            p.setdefault("reference_source", f"Opus 5.6 teacher transcription ({TEACHER_MODEL} via Anthropic OAuth)")
            p["reference_sha256"] = hashlib.sha256(rp.read_bytes()).hexdigest()
            p["reference_chars"] = len(rp.read_text(encoding="utf-8"))
    manifest["teacher_model"] = TEACHER_MODEL
    manifest["teacher_labelled_pages"] = labelled
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"labelled_this_run": done, "labelled_total": labelled, "errors": errors}, indent=2))
    return 0 if labelled == len(manifest.get("pages", [])) else 1


if __name__ == "__main__":
    raise SystemExit(main())
