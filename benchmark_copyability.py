#!/usr/bin/env python3
"""Copyability benchmark for generated searchable PDFs.

This verifies that text copied/extracted from a generated searchable PDF is
logical and usable, instead of reversed or gibberish, using PDFium (the engine
Chromium/Chrome uses for PDF text selection/copy).

The eval set lives in ``eval/ocr_copyability/`` and contains page JPEGs,
references, and manifest references to actual library PDFs. It covers:
  * text_image: originals that already have a text layer + page images
  * raster_only: scanned books whose original PDF has no usable text layer

Run:
    python3 benchmark_copyability.py
    python3 benchmark_copyability.py --manifest eval/ocr_copyability/manifest.json
"""
from __future__ import annotations

import argparse
import datetime
import difflib
import hashlib
import json
import os
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_MANIFEST = ROOT / "eval" / "ocr_copyability" / "manifest.json"
AGENTFS_ROOT = Path(os.environ.get("AGENTFS_ROOT", "/data/agentfs"))
COPY_THRESHOLD = 0.05


def normalize(text: str) -> str:
    """Normalize for copyability comparison without destroying legibility."""
    s = unicodedata.normalize("NFKC", text or "")
    out = []
    for ch in s:
        cat = unicodedata.category(ch)
        if ch == "\u0640":  # tatweel
            continue
        if cat[0] in ("C", "M", "P", "Z") or ch.isspace():
            continue
        out.append(ch.casefold())
    return "".join(out)


def similarity_cer(ref: str, hyp: str) -> float:
    ref_n, hyp_n = normalize(ref), normalize(hyp)
    if not ref_n and not hyp_n:
        return 0.0
    if not ref_n:
        return 1.0
    return max(0.0, 1.0 - difflib.SequenceMatcher(None, ref_n, hyp_n, autojunk=False).ratio())


def extract_pdfium(path: Path, page_no: int) -> str:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(path))
    try:
        if page_no < 1 or page_no > len(doc):
            raise ValueError(f"page {page_no} out of range for {path} ({len(doc)} pages)")
        tp = doc[page_no - 1].get_textpage()
        try:
            return tp.get_text_range() or ""
        finally:
            tp.close()
    finally:
        doc.close()


def extract_mupdf(path: Path, page_no: int):
    try:
        import pymupdf
    except Exception:
        try:
            from fitz import open as open_pdf
        except Exception:
            return None
        doc = open_pdf(str(path))
    else:
        doc = pymupdf.open(str(path))
    try:
        if page_no < 1 or page_no > doc.page_count:
            raise ValueError(f"page {page_no} out of range for {path}")
        return doc[page_no - 1].get_text() or ""
    finally:
        doc.close()


def resolve_path(key: str) -> Path:
    p = AGENTFS_ROOT / key
    if not p.is_file():
        alt = Path("/data/maktaba") / key
        if alt.is_file():
            return alt
    return p


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--out-json", default=str(ROOT / "eval" / "ocr_copyability" / "results" / "latest.json"))
    ap.add_argument("--out-md", default=str(ROOT / "eval" / "ocr_copyability" / "results" / "latest.md"))
    ap.add_argument("--threshold", type=float, default=COPY_THRESHOLD)
    args = ap.parse_args()

    manifest_path = Path(args.manifest)
    base = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    rows = []
    missing = []
    for p in manifest.get("pages", []):
        eid = p["id"]
        ref_path = base / p["reference"]
        img_path = base / p["image"]
        ref = ref_path.read_text(encoding="utf-8")
        if p.get("image_sha256"):
            if hashlib.sha256(img_path.read_bytes()).hexdigest() != p["image_sha256"]:
                missing.append(f"{eid}: image sha mismatch")
        if p.get("reference_sha256"):
            if hashlib.sha256(ref_path.read_bytes()).hexdigest() != p["reference_sha256"]:
                missing.append(f"{eid}: reference sha mismatch")

        original_pdf = resolve_path(p["s3_key"])
        generated_pdf = resolve_path(p["searchable_pdf_key"])
        if not original_pdf.is_file():
            missing.append(f"{eid}: original PDF missing at {original_pdf}")
            original_text = ""
        else:
            original_text = extract_pdfium(original_pdf, int(p["pdf_page"]))
        if not generated_pdf.is_file():
            missing.append(f"{eid}: searchable PDF missing at {generated_pdf}")
            generated_text = ""
        else:
            generated_text = extract_pdfium(generated_pdf, int(p["pdf_page"]))

        orig_norm = normalize(original_text)
        gen_norm = normalize(generated_text)
        orig_cer = similarity_cer(ref, original_text)
        gen_cer = similarity_cer(ref, generated_text)
        # Check reversal by comparing against reversed generated text.
        gen_rev_cer = similarity_cer(ref, generated_text[::-1])
        reversed_detected = bool(gen_norm) and gen_rev_cer + 0.15 < gen_cer and gen_rev_cer <= 0.10
        if not orig_norm:
            orig_status = "empty"
        elif orig_cer <= args.threshold:
            orig_status = "good"
        elif orig_cer <= 0.5:
            orig_status = "partial"
        else:
            orig_status = "bad"

        mupdf_text = extract_mupdf(generated_pdf, int(p["pdf_page"])) if generated_pdf.is_file() else None
        mupdf_cer = similarity_cer(ref, mupdf_text) if mupdf_text is not None else None
        rows.append(
            {
                "id": eid,
                "category": p.get("category", ""),
                "lang": p.get("lang", ""),
                "book_id": p.get("book_id", ""),
                "title": p.get("title", ""),
                "pdf_page": p.get("pdf_page"),
                "original_pdf": str(original_pdf),
                "searchable_pdf": str(generated_pdf),
                "reference_chars": len(normalize(ref)),
                "original_chars": len(orig_norm),
                "generated_chars": len(gen_norm),
                "original_status": orig_status,
                "original_cer": round(orig_cer, 4),
                "searchable_cer_pdfium": round(gen_cer, 4),
                "searchable_cer_mupdf": round(mupdf_cer, 4) if mupdf_cer is not None else None,
                "reverse_cer": round(gen_rev_cer, 4),
                "reversed_detected": reversed_detected,
                "copyable": bool(gen_norm) and gen_cer <= args.threshold and not reversed_detected,
                "original_head": original_text[:260],
                "generated_head": generated_text[:260],
            }
        )

    n = len(rows)
    passed = sum(1 for r in rows if r["copyable"])
    orig_good = sum(1 for r in rows if r["original_status"] == "good")
    orig_bad = sum(1 for r in rows if r["original_status"] in ("bad", "empty"))
    mean_orig = sum(r["original_cer"] for r in rows) / n if n else 0.0
    mean_gen = sum(r["searchable_cer_pdfium"] for r in rows) / n if n else 0.0
    mupdf_vals = [r["searchable_cer_mupdf"] for r in rows if r["searchable_cer_mupdf"] is not None]
    mean_mupdf = sum(mupdf_vals) / len(mupdf_vals) if mupdf_vals else None
    by_category = {}
    for r in rows:
        d = by_category.setdefault(r["category"], {"pages": 0, "copyable": 0})
        d["pages"] += 1
        d["copyable"] += int(r["copyable"])

    summary = {
        "evaluated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "manifest": str(manifest_path),
        "threshold_cer": args.threshold,
        "pages": n,
        "copyable_pages": passed,
        "copyable_rate": round(passed / n, 4) if n else 0.0,
        "original_good_pages": orig_good,
        "original_bad_or_empty_pages": orig_bad,
        "mean_original_cer": round(mean_orig, 4),
        "mean_searchable_cer_pdfium": round(mean_gen, 4),
        "mean_searchable_cer_mupdf": round(mean_mupdf, 4) if mean_mupdf is not None else None,
        "by_category": by_category,
        "missing_or_errors": missing,
        "passed": passed == n and not missing,
    }
    result = {"summary": summary, "pages": rows}
    out_json = Path(args.out_json)
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = [
        "# OCR copyability eval results (`maktaba-ocr-copyability-v1`)",
        "",
        f"Evaluated: `{summary['evaluated_at']}` · threshold CER <= `{args.threshold}` · PDFium/Chrome extraction",
        "",
        "## Summary",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Pages evaluated | {n} |",
        f"| Copyable searchable PDFs | {passed}/{n} ({summary['copyable_rate']*100:.0f}%) |",
        f"| Original PDFs with good text layer | {orig_good}/{n} |",
        f"| Original PDFs bad/empty/gibberish | {orig_bad}/{n} |",
        f"| Mean CER — original PDF | {mean_orig:.4f} |",
        f"| Mean CER — searchable PDF (PDFium) | {mean_gen:.4f} |",
        f"| Mean CER — searchable PDF (MuPDF, if available) | {f'{mean_mupdf:.4f}' if mean_mupdf is not None else 'n/a'} |",
        "",
        "## Per-page results",
        "",
        "| ID | Category | Lang | Original layer | Orig CER | New CER (PDFium) | New CER (MuPDF) | Copyable | Reversed? |",
        "|---|---|---|---|---:|---:|---:|---|---|",
    ]
    for r in rows:
        mupdf_col = f"{r['searchable_cer_mupdf']:.4f}" if r["searchable_cer_mupdf"] is not None else "n/a"
        lines.append(
            f"| `{r['id']}` | {r['category']} | {r['lang']} | {r['original_status']} | {r['original_cer']:.4f} | {r['searchable_cer_pdfium']:.4f} | {mupdf_col} | {'yes' if r['copyable'] else 'NO'} | {'yes' if r['reversed_detected'] else 'no'} |"
        )
    if missing:
        lines.extend(["", "## Missing / errors", ""] + [f"- {m}" for m in missing])
    out_md = Path(args.out_md)
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
