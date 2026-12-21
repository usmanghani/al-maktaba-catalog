# OCR / VLM benchmark eval set (`maktaba-ocr-benchmark-v1`)

Committed eval dataset for comparing OCR/VLM page parsers on real Al-Maktaba book pages.
`manifest.json` references the actual library data elements (S3 bucket/key, PDF page number,
source/book_id) for every page; page JPEGs (`images/`) and reference texts (`references/`) are
stored here so the benchmark is reproducible without downloading books again.

## Contents

8 pages across 4 languages/scripts:

| ID | Lang | Actual data element | Page | Reference |
|---|---|---|---|---|
| `ar_01` | ar | `dawateislami:namaz-e-janaza-ka-tariqa` | PDF p.3 | `pdftotext` text layer |
| `ar_02` | ar | `dawateislami:baqaat-il-yumn-maulid-un-nabi-clickable-pdf` | PDF p.2 | `pdftotext` text layer |
| `en_01` | en | `itwr:the-message-watermark-2` | PDF p.2 | `pdftotext` text layer |
| `en_02` | en | `itwr:the-message-watermark-2` | PDF p.3 | `pdftotext` text layer |
| `hi_01` | hi | `bahishti-zevar-ka-opration-hindi` | PDF p.2 | archive.org page-level `_djvu.xml` OCR (silver) |
| `hi_02` | hi | `bahishti-zevar-ka-opration-hindi` | PDF p.3 | archive.org page-level `_djvu.xml` OCR (silver) |
| `ur_01` | ur | `Asan.Namaz` | PDF p.8 | archive.org page-level `_djvu.xml` OCR (silver) |
| `ur_02` | ur | `Asan.Namaz` | PDF p.12 | archive.org page-level `_djvu.xml` OCR (silver) |

- All originals are from `s3://usmanghani-agentfs/<s3_key>` (private library bucket).
- Page images are deterministic `pdftoppm -jpeg -r 150 -scale-to 1400 -jpegopt quality=80` renders.
- `reference_quality` is `text_layer` for ar/en (gold-ish; PDF text layer) and `silver_ocr` for
  hi/ur (archive.org per-page OCR; noisy, useful for relative ranking not absolute CER).
- Reference text files are stored raw; metrics normalize them (NFKC, strip bidi/control chars,
  strip Arabic diacritics/tatweel, remove punctuation, collapse whitespace). CER is computed on
  compact characters and WER on normalized tokens using `difflib.SequenceMatcher` similarity
  (proxy edit distance; consistent across models).

## Run the benchmark

Requires OpenRouter key at `/data/maktaba/secrets/openrouter.key` (or `OPENROUTER_API_KEY`):

```sh
python3 benchmark_ocr.py
# choose models / concurrency / limit:
python3 benchmark_ocr.py --models qwen/qwen3-vl-30b-a3b-instruct,deepseek/deepseek-v4.1-flash-1214,deepseek/deepseek-v4.1-flash-1017,qwen/qwen3-vl-235b-a22b-instruct --workers 2
python3 benchmark_ocr.py --materialize-only   # regenerate missing page images from S3 refs
```

Outputs:
- `results/latest.json` — full per-page/per-language metrics, usage, cost, CER/WER, hypotheses
- `results/latest.md` — summary table, per-language CER, Pareto frontier, top-two recommendation

Cost is calculated from actual API `usage` tokens × live OpenRouter per-million prices
(public `/api/v1/models`; fallback built-in table if API unavailable). Pareto frontier:
models with zero errors; a model is dominated if another is no more expensive **and** has no
worse mean CER with at least one strict improvement. Top two selection = best mean CER model +
cheapest Pareto-optimal model (or runner-up by CER if only one Pareto point).

The benchmark never fabricates results if the key is missing; it exits with code 2 and a clear
configuration error.
