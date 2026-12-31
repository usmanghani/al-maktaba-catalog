# Stratified OCR held-out set — 1,000 pages (`maktaba-ocr-stratified-1000-v1`)

> Full session benchmark, agreement and production-switch results: [`docs/OCR_MODEL_EVAL_1000_REPORT.md`](../../docs/OCR_MODEL_EVAL_1000_REPORT.md).

1,000 scanned book pages (superset of the 48-page Opus set) with verbatim ground-truth references labeled by **`claude-opus-5-6`** via the harness Anthropic OAuth login (zero OpenRouter teacher credits).

## Composition & stratification
- **Languages:** 250 each of `ur`, `ar`, `hi`, `en` (the four catalog languages).
- **Hijri work eras (`work_era`):** target weights `early_h1_6` 15%, `classical_h7_10` 20%, `later_h11_15` 25%, `unclassified` 40%; redistributed within each language where pre-modern era metadata is sparse (especially `en`/`hi`).
- **Page-position role (`stratum_role`):** `prose` ~50% (20–78% into book), `front_matter` ~25% (pages 3–15), `end_apparatus` ~25% (88% to N−2).
- **Content source (`category`):** `raster_only` (`vlm_ocr` scanned pages, ~75%) and `text_image` (page-aligned `pdftotext` books, ~25%).
- **Distinct books:** chosen to use distinct books first (one page per book wherever pools allow); first 48 pages of the set are identical to `eval/ocr_stratified/manifest.json` and reuse their Opus 5.6 references.

## References to actual data elements (stored in git without ~180 MB of JPEGs)
Each entry in `manifest.json` includes:
- Original PDF in S3: **`s3_key`** (full key in `usmanghani-agentfs`), plus `s3_prefix`, `pdf_page` / `page_no`, `page_count`, `book_id`, `title`, `author`, `lang`, `fann`, `century`.
- Page JPEG provenance: **`page_jpeg_key`** (original library page JPEG under `<s3_prefix>/pages/`), **`image_s3_key`** (immutable canonical image for this exact eval page at `s3://usmanghani-agentfs/eval/ocr_stratified_1000/images/<id>.jpg`), and **`image_sha256`** (SHA-256 of the exact JPEG labeled by Opus).
- Ground-truth reference: **`reference`** (relative `.txt` path committed in `references/`), **`reference_s3_key`**, **`reference_model`** (`claude-opus-5-6`, verified server-returned model string), **`reference_sha256`**, `reference_chars`.

Images (~180 MB of JPEGs) are kept out of git to avoid bloating repository clones; fetch them from S3 with SHA-256 verification:
```bash
python3 scripts/fetch_eval_images.py --manifest eval/ocr_stratified_1000/manifest.json
# or a 200-page sample for a quick run:
python3 scripts/fetch_eval_images.py --manifest eval/ocr_stratified_1000/manifest.json --limit 200
```

## Rebuilding / re-labeling / publishing
- `scripts/build_stratified_1000.py` — deterministic seed `20261231` sampling and page rendering.
- `scripts/teacher_opus_eval.py` — `claude-opus-5-6` labeling (resumable per `.txt` reference file, periodic manifest checkpoints, 429 `Retry-After` + exponential backoff).
- `scripts/publish_eval1000.py` — syncs images/refs to S3, creates `bundle.tar` + presigned URL, imports into Maktaba's `EvalStore` via transactional `import_items_bulk`, and (`--import-only`) into Alahazratnetwork's `EvalStore`.
- Orchestrated end-to-end by `maktaba-eval1000-pipeline.service` (`deploy/maktaba-eval1000-pipeline.service`, runner `scripts/run_eval1000_pipeline.sh`).
- Both live OCR viewers import it as **“Stratified held-out 1000 (Opus 5.6)”** (paginated 60 cards/page in the Eval sets UI).
