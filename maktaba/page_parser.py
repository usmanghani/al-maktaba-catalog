#!/usr/bin/env python3
"""Standalone page image parser for Al-Maktaba OCR.

Uses a vision-language model (open-weights VLM or DeepSeek-OCR via an OpenAI-compatible
endpoint) to transcribe scanned page images. No per-page process forking: images are sent
directly over HTTP from this program/library.

Backends:
  openrouter       https://openrouter.ai/api/v1/chat/completions (requires OPENROUTER_API_KEY
                   or /data/maktaba/secrets/openrouter.key)
  openai-compatible any local/remote OpenAI-compatible endpoint (e.g. vLLM serving
                   deepseek-ai/DeepSeek-OCR or deepseek-ai/DeepSeek-OCR-2)

Environment:
  MAKTABA_OCR_BACKEND     openrouter (default) | openai-compatible
  MAKTABA_OCR_MODEL       default qwen/qwen3-vl-30b-a3b-instruct (strong open-weights
                          multilingual OCR/layout VLM on OpenRouter); alternatively
                          deepseek/deepseek-v4.1-flash-1214 or a self-hosted DeepSeek-OCR model id
  MAKTABA_OCR_BASE_URL    for openai-compatible, e.g. http://127.0.0.1:8000/v1
  MAKTABA_OCR_API_KEY     optional key override; OpenRouter falls back to key file
  MAKTABA_OCR_KEY_FILE    default /data/maktaba/secrets/openrouter.key
  MAKTABA_OCR_CONCURRENCY default 2
"""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_MODEL = "qwen/qwen3-vl-30b-a3b-instruct"
DEFAULT_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_KEY_FILE = "/data/maktaba/secrets/openrouter.key"
SYSTEM_PROMPT = (
    "You are an expert OCR and historical Islamic book page parser. Transcribe all visible "
    "text on the page exactly as printed, preserving the original language and script "
    "(Arabic, Urdu, Persian, Hindi, English, etc.). Do not translate, summarize, transliterate, "
    "correct spelling, or add commentary. Preserve reading order, headings, line breaks, "
    "paragraph breaks, verse/Quran markers, punctuation, footnotes, page numbers, and "
    "tables/formulas where visible. Return ONLY the page transcription. If the page is blank, "
    "return [BLANK]; if it is unreadable, return [UNREADABLE]."
)


class OcrConfigError(RuntimeError):
    pass


class OcrRequestError(RuntimeError):
    pass


def _read_key(path: Optional[str] = None) -> str:
    env = os.environ.get("MAKTABA_OCR_API_KEY", "").strip() or os.environ.get("OPENROUTER_API_KEY", "").strip()
    if env:
        return env
    key_file = Path(path or os.environ.get("MAKTABA_OCR_KEY_FILE") or DEFAULT_KEY_FILE)
    try:
        return key_file.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def get_ocr_config(backend: Optional[str] = None, model: Optional[str] = None, base_url: Optional[str] = None) -> Dict[str, Any]:
    backend = (backend or os.environ.get("MAKTABA_OCR_BACKEND") or "openrouter").lower()
    model = model or os.environ.get("MAKTABA_OCR_MODEL") or DEFAULT_MODEL
    key = _read_key()
    if backend == "openrouter":
        if not key:
            raise OcrConfigError(
                "OpenRouter API key missing; set OPENROUTER_API_KEY or write /data/maktaba/secrets/openrouter.key"
            )
        url = base_url or DEFAULT_OPENROUTER_URL
    elif backend in ("openai-compatible", "openai_compatible", "local"):
        backend = "openai-compatible"
        raw = base_url or os.environ.get("MAKTABA_OCR_BASE_URL") or "http://127.0.0.1:8000/v1"
        url = raw.rstrip("/") + "/chat/completions"
    else:
        raise OcrConfigError(f"unsupported OCR backend: {backend}")
    return {"backend": backend, "model": model, "url": url, "api_key": key}


def _clean_response_text(content: Any) -> str:
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and item.get("type") in ("text", "output_text", None):
                parts.append(item.get("text", ""))
            elif isinstance(item, str):
                parts.append(item)
        content = "\n".join(parts)
    text = str(content or "").strip()
    # Remove accidental markdown fences around the whole transcription.
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n?", "", text)
        text = re.sub(r"\n?```\s*$", "", text)
    return text.strip()


def parse_image(
    image_path: str | Path,
    model: Optional[str] = None,
    backend: Optional[str] = None,
    base_url: Optional[str] = None,
    extra_prompt: str = "",
    max_tokens: int = 16384,
    timeout: float = 120.0,
    max_attempts: int = 3,
    reasoning_effort: Optional[str] = None,
) -> Dict[str, Any]:
    """Send one page image to the configured VLM and return the transcription."""
    image_path = Path(image_path)
    if not image_path.is_file():
        raise FileNotFoundError(str(image_path))
    cfg = get_ocr_config(backend=backend, model=model, base_url=base_url)
    mime = mimetypes.guess_type(str(image_path))[0] or "image/jpeg"
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    user_text = "Transcribe this page image."
    if extra_prompt:
        user_text += " " + extra_prompt
    body = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}", "detail": "high"}},
                ],
            },
        ],
        "temperature": 0,
        "max_tokens": int(max_tokens),
    }
    if reasoning_effort:
        body["reasoning_effort"] = str(reasoning_effort)
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    if cfg["backend"] == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/usmanghani/al-maktaba-catalog"
        headers["X-Title"] = "Al-Maktaba Catalog OCR"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    last_error = ""
    for attempt in range(1, max_attempts + 1):
        t0 = time.time()
        try:
            req = urllib.request.Request(cfg["url"], data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            parsed = json.loads(raw.decode("utf-8"))
            if "error" in parsed and not parsed.get("choices"):
                raise OcrRequestError(f"provider error: {parsed.get('error')}")
            choices = parsed.get("choices") or []
            if not choices:
                raise OcrRequestError("provider returned no choices")
            message = choices[0].get("message") or {}
            text = _clean_response_text(message.get("content"))
            finish_reason = choices[0].get("finish_reason")
            if finish_reason == "length":
                # Reasoning models can burn the whole max_tokens budget before
                # emitting transcription; never silently ingest empty pages.
                raise OcrRequestError(
                    f"OCR response truncated (finish_reason=length, max_tokens={int(max_tokens)})"
                )
            if not text:
                raise OcrRequestError("OCR provider returned empty transcription")
            return {
                "text": text,
                "model": cfg["model"],
                "backend": cfg["backend"],
                "usage": parsed.get("usage"),
                "finish_reason": finish_reason,
                "latency_s": round(time.time() - t0, 3),
                "attempts": attempt,
                "image": str(image_path),
            }
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:500]
            except Exception:
                pass
            last_error = f"HTTP {exc.code}: {detail}"
            if exc.code not in (408, 409, 425, 429, 500, 502, 503, 504):
                raise OcrRequestError(last_error) from exc
        except OcrRequestError as exc:
            last_error = str(exc)
            if last_error.startswith("OCR response truncated") or last_error.startswith("OCR provider returned empty"):
                break
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        if attempt < max_attempts:
            time.sleep(min(30.0, 2.0 ** attempt + 0.25 * attempt))
    raise OcrRequestError(f"OCR failed after {max_attempts} attempts: {last_error}")


def check_ocr_config() -> Dict[str, Any]:
    try:
        cfg = get_ocr_config()
        return {"ok": True, "backend": cfg["backend"], "model": cfg["model"], "url": cfg["url"],
                "key_present": bool(cfg.get("api_key"))}
    except OcrConfigError as exc:
        return {"ok": False, "error": str(exc),
                "backend": os.environ.get("MAKTABA_OCR_BACKEND", "openrouter"),
                "model": os.environ.get("MAKTABA_OCR_MODEL", DEFAULT_MODEL),
                "key_present": bool(_read_key())}


def pdf_page_count(pdf_path: str | Path, timeout: float = 30.0) -> int:
    """Return the number of pages in a PDF using pdfinfo."""
    proc = subprocess.run(["pdfinfo", str(pdf_path)], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"pdfinfo failed ({proc.returncode}): {proc.stderr[:300]}")
    m = re.search(r"^Pages:\s+(\d+)", proc.stdout, re.M)
    if not m:
        raise RuntimeError("pdfinfo did not report Pages")
    return int(m.group(1))


def rasterize_pdf(
    pdf_path: str | Path,
    out_dir: str | Path,
    dpi: int = 150,
    max_dim: int = 1400,
    jpeg_quality: int = 78,
    first_page: Optional[int] = None,
    last_page: Optional[int] = None,
    max_pages: int = 0,
    timeout: float = 300.0,
) -> List[Path]:
    """Rasterize PDF pages to JPEG page images with pdftoppm (poppler-utils)."""
    pdf_path = Path(pdf_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("page-*.jpg"):
        old.unlink()
    prefix = out_dir / "raw"
    cmd = [
        "pdftoppm", "-jpeg", "-r", str(int(dpi)), "-scale-to", str(int(max_dim)),
        "-jpegopt", f"quality={int(jpeg_quality)}",
    ]
    if first_page:
        cmd += ["-f", str(int(first_page))]
    if last_page:
        cmd += ["-l", str(int(last_page))]
    cmd += [str(pdf_path), str(prefix)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"pdftoppm failed ({proc.returncode}): {proc.stderr[:300]}")
    raw_files = sorted(out_dir.glob("raw-*.jpg"), key=lambda p: int(re.search(r"(\d+)$", p.stem).group(1)))
    if max_pages and max_pages > 0:
        # Remove extra rasterized files beyond the cap.
        for extra in raw_files[max_pages:]:
            extra.unlink()
        raw_files = raw_files[:max_pages]
    pages: List[Path] = []
    for idx, raw in enumerate(raw_files, 1):
        target = out_dir / f"page-{idx:04d}.jpg"
        raw.replace(target)
        pages.append(target)
    return pages


def parse_pdf(
    pdf_path: str | Path,
    pages_dir: str | Path,
    max_pages: int = 0,
    dpi: int = 150,
    max_dim: int = 1400,
    workers: Optional[int] = None,
    model: Optional[str] = None,
    backend: Optional[str] = None,
    base_url: Optional[str] = None,
    max_tokens: int = 16384,
    first_page: Optional[int] = None,
    last_page: Optional[int] = None,
    reasoning_effort: Optional[str] = None,
) -> List[Dict[str, Any]]:
    pages = rasterize_pdf(
        pdf_path, pages_dir, dpi=dpi, max_dim=max_dim, max_pages=max_pages,
        first_page=first_page, last_page=last_page,
    )
    n_workers = max(1, int(workers or os.environ.get("MAKTABA_OCR_CONCURRENCY") or 2))
    results: List[Dict[str, Any]] = [{} for _ in pages]

    def work(idx: int, page_path: Path) -> None:
        res = parse_image(
            page_path, model=model, backend=backend, base_url=base_url, max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
        res["page"] = idx
        res["image"] = str(page_path)
        results[idx - 1] = res

    with ThreadPoolExecutor(max_workers=n_workers) as pool:
        futures = [pool.submit(work, idx, p) for idx, p in enumerate(pages, 1)]
        for fut in futures:
            fut.result()
    return results


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_img = sub.add_parser("parse-image")
    p_img.add_argument("image")
    p_img.add_argument("--model")
    p_img.add_argument("--backend")
    p_img.add_argument("--base-url")
    p_img.add_argument("--extra-prompt", default="")
    p_img.add_argument("--max-tokens", type=int, default=16384)
    p_img.add_argument("--out")
    p_img.add_argument("--json", action="store_true")
    p_pdf = sub.add_parser("parse-pdf")
    p_pdf.add_argument("pdf")
    p_pdf.add_argument("--pages-dir", required=True)
    p_pdf.add_argument("--max-pages", type=int, default=0)
    p_pdf.add_argument("--dpi", type=int, default=150)
    p_pdf.add_argument("--max-dim", type=int, default=1400)
    p_pdf.add_argument("--workers", type=int)
    p_pdf.add_argument("--model")
    p_pdf.add_argument("--backend")
    p_pdf.add_argument("--base-url")
    p_pdf.add_argument("--out-jsonl")
    sub.add_parser("check-config")
    args = parser.parse_args(argv)
    if args.cmd == "check-config":
        print(json.dumps(check_ocr_config(), ensure_ascii=False, indent=1))
        return 0
    if args.cmd == "parse-image":
        res = parse_image(
            args.image, model=args.model, backend=args.backend, base_url=args.base_url,
            extra_prompt=args.extra_prompt, max_tokens=args.max_tokens,
        )
        if args.out:
            Path(args.out).write_text(res["text"], encoding="utf-8")
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=1))
        else:
            print(res["text"])
        return 0
    if args.cmd == "parse-pdf":
        results = parse_pdf(
            args.pdf, args.pages_dir, max_pages=args.max_pages, dpi=args.dpi, max_dim=args.max_dim,
            workers=args.workers, model=args.model, backend=args.backend, base_url=args.base_url,
        )
        if args.out_jsonl:
            with open(args.out_jsonl, "w", encoding="utf-8") as fh:
                for r in results:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            print(f"wrote {len(results)} pages to {args.out_jsonl}", file=sys.stderr)
        else:
            for r in results:
                print(f"--- page {r.get('page')} ---")
                print(r.get("text", ""))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
