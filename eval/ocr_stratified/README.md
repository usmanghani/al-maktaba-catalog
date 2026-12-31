# Stratified held-out OCR eval set (`maktaba-ocr-stratified-48-v1`)

Built because the 11-page teacher pilot (`eval/ocr_teacher/`) was too small and had
no held-out separation from prompt/recipe selection.

## Composition

- **48 pages from 48 distinct books**, rendered from the PDFs at 130 DPI.
- **Languages:** 12 each in Arabic (`ar`), Urdu (`ur`), Hindi (`hi`), English (`en`).
- **Time strata:** Hijri work/author `century` buckets:
  - `early_h1_6` (12 pages), `classical_h7_10` (10), `later_h11_15` (12), `unclassified` (14).
  - `hi` has very few H7–10 books in the catalog, so under-populated era cells are topped up
    from other eras of the same language (`work_era` records the actual era, `target_era` the slot).
- **Page roles:** 16 prose (~30% into book), 16 mid-body (~55%), 16 end apparatus/index (~88%).
- **Source diversity:** 24 dawateislami, 8 archive, 7 aswajabooks, 7 alahazratnetwork, plus
  archivefile/gdrive; mix of `vlm_ocr` (34), `pdftotext` (8), and `archive_djvu` (6) PDFs.

`manifest.json` stores image paths, S3 keys, PDF page numbers, strata fields and SHA-256 hashes.
Page JPEGs are in `images/`; teacher references in `references/`.

## Teacher: Claude Opus 5.6 (server-verified)

References were produced by **`scripts/teacher_opus_eval.py`**, which calls **`claude-opus-5-6`**
directly on the Anthropic Messages API using OMP's Anthropic OAuth login (`~/.omp/agent/agent.db`).
Every page's `reference_model` in `manifest.json` is the **model string returned by Anthropic's
server** (`claude-opus-5-6`), not a self-reported label. All 48 pages labelled in ~96 seconds with
**0 errors and $0 OpenRouter spend**.

(Note: an earlier attempt used `task` subagents and then `reviewer` subagents, but OMP's `@slow`
role had been switched to Kimi — outputs from those non-Opus agents were discarded.)

## Held-out validation on DeepSeek Flash 1017

`scripts/benchmark_ocr_heldout.py` compared, on **all 48 unseen pages** with no tuning on them:

| Variant | Model | max_tokens | Preprocessing | Prompt |
|---|---|---|---|---|
| `baseline` | `deepseek/deepseek-v4.1-flash-1017` | 16384 | Whole page | Default `SYSTEM_PROMPT` |
| `strips4x2_psys` | same | 16384 | 4 strips at 2x Lanczos (`parse_page_strips`) | `STRIP_OCR_SYSTEM_PROMPT` |

Both run with `temperature=0` and `reasoning_effort="none"`.

### Results (31 December 2026)

| Metric | Baseline | 4-strip + prompt | Change |
|---|---:|---:|---:|
| Mean CER | **0.3095** | **0.1564** | **−49.5%** |
| Mean WER | **0.3724** | **0.2294** | **−38.4%** |
| Failed pages | **2 / 48** | **0 / 48** | −2 |
| Cost per page | $0.00033 | $0.00068 | 2.0x on clean pages |

- Paired wins/losses on CER: strips win **35**, lose **9** (4 ties).
- Total OpenRouter spend for the entire validation: **$0.0486**.
- By language (baseline CER → strips CER):
  - **Urdu:** 0.3000 → **0.1036**
  - **Arabic:** 0.1797 → **0.1428**
  - **English:** 0.0149 → **0.0079**
  - **Hindi:** 0.7435 → **0.3714**
- By era, strips beat baseline on every era bucket (`classical_h7_10` 0.155 → 0.102, `later_h11_15`
  0.433 → 0.213, etc.).

### Important finding on Hindi

Inspection of worst Hindi pages showed the whole-page baseline frequently **transliterated Hindi
(Devanagari) into Urdu script** (e.g. CER 0.998 while the text was semantically similar). The 4-strip
prompt's explicit "keep original script, never transliterate" rule corrected several of these to
CER ~0.012, but heavy Arabic/Urdu-content Hindi pages still sometimes drift script (one remains
0.64 CER). Strip preprocessing is a large gain, not a complete fix for low-res scans or Hindi/Urdu
script drift.

## Adoption

Following this held-out validation, OCR workers run `--strips 4` (still model `1017`, still
`max_tokens=16384`, `reasoning_effort=none`). Failed/unreadable strips fail the page loudly
instead of silently dropping text.

## Manage these items in the web UI

The exact 48 items (with images, references, strata tags, and per-page baseline/strips CER metrics)
are imported into the **"Stratified held-out 48 (Opus 5.6)"** eval set on both sites:

- Maktaba: <https://catalog.maktaba.stream/ocr> → **Eval sets** tab (login required).
- Alahazratnetwork: <https://www.alahazratnetwork.org/ocr-viewer/> → **Eval sets** tab (viewing and
  export are public; edits require the eval admin key stored in `EVAL_ADMIN_KEY` in
  `~/.config/alahazrat-chat/env` on DreamHost).
