# OCR copyability eval set (`maktaba-ocr-copyability-v1`)

This eval set exists because OCR quality and PDF **copyability** are separate
problems: a PDF can look fine yet copy reversed, gibberish, or nothing at all.

## Dataset

`manifest.json` references 7 real pages from the library, with rendered page
JPEGs in `images/` and stored reference text in `references/`:

| Category | What the original PDF has | Pages |
|---|---|---|
| `text_image` | A text layer plus scanned page images | 3 |
| `raster_only` | Scanned raster pages; no usable text layer (empty, legacy-font gibberish, or only a URL) | 4 |

Languages: Arabic, Urdu, Hindi, English. Each manifest entry records the
actual `s3_key` of the original PDF, the PDF page number, `searchable_pdf_key`,
image/reference SHA-256 hashes, and the reference source (`vlm_ocr` or
`pdftotext` stored page text).

## What it checks

`benchmark_copyability.py` extracts the page text from:

1. the **original PDF** as a baseline, and
2. the **generated searchable PDF** (`searchable-pdfs/<lang>/<book>.pdf`).

Primary extractor: **PDFium** (`pypdfium2`), the engine used by
Chromium/Chrome for selecting/copying PDF text. If PyMuPDF is installed, it is
also measured as a second engine. Normalization: NFKC, strip control/bidi
format characters, combining diacritics, tatweel, punctuation and whitespace,
casefold. A page is **copyable** when normalized CER <= 0.05 against its
reference and the extraction is not reversed (reversal is tested explicitly).

```sh
python3 benchmark_copyability.py
# optionally with MuPDF installed:
PYTHONPATH=/tmp/pdflibs python3 benchmark_copyability.py
```

Outputs: `results/latest.json` and `results/latest.md`.

## Results (31 December 2026)

- Original PDFs: **0/7 good text layers**, 4/7 empty or gibberish, mean CER **0.6417**.
- Regenerated searchable PDFs after the bidi fix: **7/7 copyable**, mean CER
  **0.0018** (PDFium) and **0.0121** (MuPDF).
- Per-category: `raster_only` 4/4, `text_image` 3/3.

### Root cause fixed

The old searchable-PDF generator wrote logical-order Unicode into ReportLab's
text stream. PDFium and MuPDF apply bidi reordering on extraction for RTL
text, so Arabic/Urdu copy came out with reversed characters/words. The
generators now write **bidi visual order** (`python-bidi` `get_display`, base
`R` for ar/ur/fa/ps/sd/ug, `L` otherwise) and choose the Devanagari font for
Hindi. Both `scripts/build_searchable_pdf.py` and
`deploy/alahazrat-chat/scripts/build_searchable_pdf.py` contain this fix.

### About the OCR quality claim

The earlier 8-page benchmark (`eval/ocr_benchmark/results/latest.md`) shows
recognition accuracy is **not uniformly poor**: English CER 0.61%, Hindi
3.82%, but Arabic 23.54% and Urdu 25.71% for the chosen model (mean 13.42%).
So "OCR is not good" is fair for Arabic/Urdu recognition, but not for
English/Hindi. Copyability was a separate real bug: original PDFs and the old
generated PDFs failed copy extraction; regenerated PDFs now pass the
copyability check while still inheriting whatever OCR recognition errors exist.
