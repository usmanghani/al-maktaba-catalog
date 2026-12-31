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
    system_prompt: Optional[str] = None,
    retry_on_length: bool = False,
    provider: Optional[str] = None,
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
            {"role": "system", "content": system_prompt or SYSTEM_PROMPT},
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
    prov = provider or os.environ.get("MAKTABA_OCR_PROVIDER") or ""
    if prov and cfg["backend"] == "openrouter":
        body["provider"] = {"order": [p.strip() for p in prov.split(",") if p.strip()], "allow_fallbacks": True}
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    if cfg["backend"] == "openrouter":
        headers["HTTP-Referer"] = "https://github.com/usmanghani/al-maktaba-catalog"
        headers["X-Title"] = "Al-Maktaba Catalog OCR"
    last_error = ""
    for attempt in range(1, max_attempts + 1):
        t0 = time.time()
        try:
            if attempt > 1:
                # Vary the payload on retries so OpenRouter's cache-aware routing
                # does not pin the retry to the same repetition-looping provider.
                content = body["messages"][1]["content"]
                for part in content:
                    if part.get("type") == "text":
                        part["text"] = part["text"].split("\n[retry ")[0] + f"\n[retry {attempt}-{int(time.time())}]"
                        break
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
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
                # Salvage real text when the model emitted plenty of non-repetitive
                # transcription before hitting the cap; reject pure repetition loops.
                if text and len(text) >= 60 and not _looks_repetitive(text):
                    return {
                        "text": text,
                        "model": cfg["model"],
                        "backend": cfg["backend"],
                        "usage": (parsed.get("usage") or {}),
                        "finish_reason": "length_salvaged",
                        "latency_s": round(time.time() - t0, 3),
                        "partial": True,
                        "image": str(image_path),
                    }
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
            if last_error.startswith("OCR provider returned empty"):
                break
            if last_error.startswith("OCR response truncated") and not (retry_on_length and attempt < max_attempts):
                break
        except Exception as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        if attempt < max_attempts:
            time.sleep(min(30.0, 2.0 ** attempt + 0.25 * attempt))
    raise OcrRequestError(f"OCR failed after {attempt} attempts: {last_error}")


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


STRIP_OCR_SYSTEM_PROMPT = """You are a meticulous OCR engine for scanned book pages in Arabic, Urdu, Persian, Hindi and English. Produce a verbatim, character-for-character transcription of the text printed on the page.

Rules:
1. Keep the original language and script. Never translate, transliterate, summarize, modernize, complete, or comment.
2. Copy what is printed, not what you expect. Do not correct spelling, grammar, spacing or punctuation, and do not replace a printed quotation or hadith with its well-known wording.
3. Keep every line break as printed. Include headings, page numbers, verse markers, footnote markers, footnotes and running headers/footers, each where it appears on the page.
4. Keep all diacritics (harakat, shadda, tanwin, nukta, matras, chandrabindu) and the digits in the form printed (Arabic-Indic, Extended Arabic-Indic, Devanagari or Latin).
5. Reading order: top to bottom. Where a passage is set in parallel columns, transcribe one whole column before starting the next; never interleave lines from different columns. For Arabic, Urdu and Persian pages take the right column first, then the left. After a multi-column passage, continue with the full-width text below it.
6. Tables and tables of contents: one printed row per line, cells separated by a tab, in reading order. If a table is set in two side-by-side halves, finish the right half before the left half.
7. Omit overlaid website watermarks and website URL lines that were stamped on the scan and are not part of the book. Omit background watermarks, logos and ornaments.
8. Each piece of text appears exactly once. Do not repeat lines.

Output only the transcription as plain text, without Markdown or code fences. If the page is blank return [BLANK]; if it is unreadable return [UNREADABLE]."""


def make_strips(
    image_path: str | Path,
    out_dir: str | Path,
    strips: int = 4,
    scale: float = 2.0,
    quality: int = 92,
) -> List[Path]:
    """Cut a page image into ``strips`` horizontal strips at low-detail rows and upscale."""
    from PIL import Image, ImageFilter

    image_path = Path(image_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    im = Image.open(image_path).convert("RGB")
    h = im.height
    n = max(1, int(strips))
    if n == 1:
        t = im.resize((round(im.width * scale), round(h * scale)), Image.LANCZOS) if scale != 1.0 else im
        out = out_dir / f"{image_path.stem}_s0.jpg"
        t.save(out, "JPEG", quality=quality)
        return [out]
    edges = im.convert("L").filter(ImageFilter.FIND_EDGES).crop((5, 0, im.width - 5, h)).resize((1, h), Image.BOX)
    row = list(edges.getdata())
    sm = [sum(row[max(0, y - 3):y + 4]) / len(row[max(0, y - 3):y + 4]) for y in range(h)]
    cuts = [0]
    for i in range(1, n):
        c = h * i // n
        w = max(1, int(h * 0.25 / n))
        lo, hi = max(1, c - w), min(h - 1, c + w)
        cuts.append(min(range(lo, hi + 1), key=lambda y: (sm[y], abs(y - c))))
    cuts.append(h)
    out_paths: List[Path] = []
    for i in range(n):
        piece = im.crop((0, cuts[i], im.width, cuts[i + 1]))
        piece = piece.resize((max(1, round(piece.width * scale)), max(1, round(piece.height * scale))), Image.LANCZOS)
        dest = out_dir / f"{image_path.stem}_strip{i + 1}.jpg"
        piece.save(dest, "JPEG", quality=quality)
        out_paths.append(dest)
    return out_paths


def _clean_strip_text(text: str) -> str:
    import unicodedata
    url_line = re.compile(r"^[\W_]*(?:https?://\S+|www\.\S+|(?:[a-z0-9-]+\.)+(?:org|com|net|info|pk)(?:/\S*)?)[\W_]*$", re.I)
    out = []
    for line in unicodedata.normalize("NFC", text or "").split("\n"):
        line = re.sub(r"[ \u00a0]+", " ", re.sub(r" *\t *", "\t", line)).strip(" ")
        if line and url_line.match(line):
            continue
        out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def _looks_repetitive(text: str) -> bool:
    """Detect degenerate output where one phrase or line repeats over and over."""
    s = (text or "").strip()
    if len(s) < 120:
        return False
    tail = s[-600:]
    for n in (16, 24, 32):
        unit = tail[-n:]
        if unit.strip() and tail.count(unit) >= 6:
            return True
    lines = [ln.strip() for ln in s.splitlines() if len(ln.strip()) >= 12]
    if len(lines) >= 6 and len(set(lines)) <= len(lines) // 3:
        return True
    return False


def parse_page_strips(
    image_path: str | Path,
    strips: int = 4,
    scale: float = 2.0,
    *,
    model: Optional[str] = None,
    backend: Optional[str] = None,
    base_url: Optional[str] = None,
    max_tokens: int = 16384,
    timeout: float = 60.0,
    max_attempts: int = 2,
    reasoning_effort: Optional[str] = "none",
    system_prompt: Optional[str] = None,
) -> Dict[str, Any]:
    """Transcribe a page via horizontal strips.

    Blank and [UNREADABLE] strips are omitted from the joined page text.
    """
    import tempfile

    t0 = time.time()
    image_path = Path(image_path)
    with tempfile.TemporaryDirectory(prefix="ocr-strips-") as td:
        paths = make_strips(image_path, td, strips=strips, scale=scale)

        # A single strip of a page never needs 16k output tokens (~15 lines is <=2k);
        # bounding per-strip output prevents runaway loops from burning 16k tokens.
        strip_max_tokens = min(max(256, int(max_tokens)), 2048)

        def run_one(p: Path):
            try:
                return parse_image(
                    p, model=model, backend=backend, base_url=base_url, max_tokens=strip_max_tokens,
                    timeout=timeout, max_attempts=max_attempts, reasoning_effort=reasoning_effort,
                    system_prompt=system_prompt or STRIP_OCR_SYSTEM_PROMPT, retry_on_length=True,
                )
            except Exception as exc:
                return {"text": "", "error": f"{type(exc).__name__}: {exc}", "model": model or "", "usage": {}}

        with ThreadPoolExecutor(max_workers=min(4, max(1, strips))) as pool:
            results = list(pool.map(run_one, paths))

    errors = [r for r in results if r.get("error")]
    if results and len(errors) == len(results):
        raise OcrRequestError(f"all {len(results)} strips failed: {errors[0]['error'][:160]}")

    texts: List[str] = []
    failed_strips = len(errors)
    unreadable = 0
    tot_prompt = 0
    tot_completion = 0
    tot_cost = 0.0
    model_id = model or ""
    for r in results:
        model_id = r.get("model") or model_id
        u = r.get("usage") or {}
        tot_prompt += int(u.get("prompt_tokens") or 0)
        tot_completion += int(u.get("completion_tokens") or 0)
        tot_cost += float(u.get("cost") or 0.0)
        t = (r.get("text") or "").strip()
        # A single sparse/margin strip can be labelled [UNREADABLE] by the model;
        # omit it from the page text (as in the validated pilot recipe) instead of
        # discarding the other strips' text and failing the page.
        if t.upper() == "[UNREADABLE]":
            unreadable += 1
            continue
        if t and t.upper() != "[BLANK]":
            texts.append(_clean_strip_text(t))
    return {
        "text": "\n".join(x for x in texts if x).strip(),
        "model": model_id,
        "backend": backend or "openrouter",
        "usage": {"prompt_tokens": tot_prompt, "completion_tokens": tot_completion, "cost": tot_cost} if results else {},
        "finish_reason": "stop",
        "latency_s": round(time.time() - t0, 3),
        "attempts": 1,
        "strips": strips,
        "unreadable_strips": unreadable,
        "failed_strips": failed_strips,
        "image": str(image_path),
    }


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
    strips: int = 1,
    strip_scale: float = 2.0,
    allow_partial: bool = False,
) -> List[Dict[str, Any]]:
    pages = rasterize_pdf(
        pdf_path, pages_dir, dpi=dpi, max_dim=max_dim, max_pages=max_pages,
        first_page=first_page, last_page=last_page,
    )
    n_workers = max(1, int(workers or os.environ.get("MAKTABA_OCR_CONCURRENCY") or 2))
    results: List[Dict[str, Any]] = [{} for _ in pages]

    def work(idx: int, page_path: Path) -> None:
        try:
            if int(strips or 1) > 1:
                res = parse_page_strips(
                    page_path, strips=int(strips), scale=float(strip_scale), model=model, backend=backend,
                    base_url=base_url, max_tokens=max_tokens,
                    reasoning_effort=reasoning_effort if reasoning_effort is not None else "none",
                )
            else:
                res = parse_image(
                    page_path, model=model, backend=backend, base_url=base_url, max_tokens=max_tokens,
                    reasoning_effort=reasoning_effort,
                )
        except Exception as exc:
            if not allow_partial:
                raise
            res = {"text": "", "error": f"{type(exc).__name__}: {exc}", "model": model or "", "backend": backend or "openrouter"}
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
