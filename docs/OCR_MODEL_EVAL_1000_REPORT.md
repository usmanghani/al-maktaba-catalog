# OCR Model Evaluation, 1,000-Page Opus Eval Set & Production Switch Report (2026-12-31)

This document collects all results produced in the session that expanded the OCR eval set from 48 to **1,000 pages** (labeled by `claude-opus-5-6`), benchmarked **Gemini 3.8 Flash**, **Gemini 3.5 Flash Lite** and **DeepSeek 1017**, measured agreement with Opus 5.6, and switched the production OCR workers to **Gemini 3.8 Flash whole-page**.

---

## 1. Executive summary & production switch

- **Requested model check:** `gemini-3.8-flash-lite` **does not exist** on OpenRouter (`GET /api/v1/models` checked). Google 3.8 family has `google/gemini-3.8-flash` ($0.825 input / $4.125 output per 1M tokens); newest Flash Lite is `google/gemini-3.5-flash-lite` ($0.30 / $2.50).
- **Critical Gemini API constraint:** Gemini 3.5 Flash Lite and 3.8 Flash **reject `reasoning_effort="none"`** with HTTP 400 (`Reasoning is mandatory for this endpoint and cannot be disabled`). Using **`reasoning_effort="low"`** works and emits **0 reasoning tokens** on this benchmark. Without `"low"` (default reasoning), Gemini 3.8 Flash burned 1,560 reasoning tokens/page on smoke tests ($0.00905/page, 13.2s vs $0.00319/page, 4.3s with `low`).
- **Winner & production switch:** **`google/gemini-3.8-flash` whole-page** (`--strips 1`, `--reasoning-effort low`, `--max-tokens 16384`, no `MAKTABA_OCR_PROVIDER` pinning). All 4 `maktaba-ocr-worker@1..4` services run this configuration (`deploy/maktaba-ocr-worker@.service`).

---

## 2. Benchmarks against `claude-opus-5-6` references

### 2a. 48-page pilot comparison (whole-page + 4-strip)
Set: `eval/ocr_stratified/manifest.json` (48 pages, 12 each `ar`/`ur`/`hi`/`en`). Committed summaries:
[`eval/ocr_stratified/results/model_compare/summary.md`](../eval/ocr_stratified/results/model_compare/summary.md) and `summary.json`.

| Model | Recipe | Mean CER | Mean WER | Failed | Mean s/page | $/page | ar CER | ur CER | hi CER | en CER |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| DeepSeek 1017 | whole | 0.3349 | 0.3984 | 3 | 4.02s | $0.00031 | 0.1956 | 0.2857 | 0.8444 | 0.0140 |
| DeepSeek 1017 | 4-strip | 0.1711 | 0.2435 | 0 | 7.56s | $0.00065 | 0.1423 | 0.1010 | 0.4325 | 0.0085 |
| Gemini 3.5 Flash Lite | whole | 0.0884 | 0.1585 | 1 | 2.63s | $0.00175 | 0.0695 | 0.1163 | 0.1522 | 0.0158 |
| Gemini 3.5 Flash Lite | 4-strip | 0.0717 | 0.1425 | 0 | 7.41s | $0.00324 | 0.0657 | 0.0727 | 0.1387 | 0.0097 |
| **Gemini 3.8 Flash** | **whole** | **0.0378** | **0.0897** | **0** | **5.27s** | **$0.00313** | 0.0518 | 0.0657 | **0.0216** | 0.0122 |
| Gemini 3.8 Flash | 4-strip | 0.0460 | 0.0911 | 0 | 7.09s | $0.00683 | 0.0458 | 0.0606 | 0.0702 | **0.0075** |

(Note: the earlier published DeepSeek 4-strip result `strips4x2_psys` before the later parser changes — per-strip 2,048 output cap and non-fatal `[UNREADABLE]` omission — measured mean CER 0.1564 / WER 0.2294 / 0 failed on this same 48-page set.)

### 2b. Full 1,000-page benchmark (whole-page)
Evaluated at `2026-12-31T09:26:53Z` on all **1,000 Opus-labeled pages**. Total OpenRouter spend across all three 1,000-page runs: **$5.10**. Committed summaries:
[`eval/ocr_stratified_1000/results/model_compare/summary.md`](../eval/ocr_stratified_1000/results/model_compare/summary.md) and `summary.json` (includes per-page CER for all 1,000 pages × 3 models).

| Model (whole page) | Mean CER | Mean WER | Failed pages | Mean s/page | $/page | ar CER | ur CER | hi CER | en CER |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`google/gemini-3.8-flash`** | **0.0426** | **0.0865** | **0** | **5.24s** | **$0.00303** | **0.0544** | **0.0370** | **0.0491** | **0.0299** |
| `google/gemini-3.5-flash-lite` | **0.0816** | **0.1343** | 2 | **2.79s** | **$0.00172** | 0.0738 | 0.0843 | 0.1288 | 0.0395 |
| `deepseek/deepseek-v4.1-flash-1017` | 0.1981 | 0.2525 | **30** | 3.80s | $0.00036 | 0.1246 | 0.1743 | 0.4600 | 0.0334 |

**Per-language CER / WER (verbatim from committed `summary.json`):**

| Language | Gemini 3.8 Flash CER / WER | Gemini 3.5 Flash Lite CER / WER | DeepSeek 1017 CER / WER |
|---|---|---|---|
| ar (250) | 0.0544 / 0.0950 | 0.0738 / 0.1220 | 0.1246 / 0.1857 |
| ur (250) | 0.0370 / 0.0745 | 0.0843 / 0.1329 | 0.1743 / 0.2444 |
| hi (250) | 0.0491 / 0.1334 | 0.1288 / 0.2209 | 0.4600 / 0.5216 |
| en (250) | 0.0299 / 0.0433 | 0.0395 / 0.0614 | 0.0334 / 0.0582 |

**Stratified breakdown on Gemini 3.8 Flash whole (from cached per-page CERs):**
- Work era CER: `early_h1_6` **0.0373** (156 pages), `classical_h7_10` **0.0421** (202), `later_h11_15` **0.0483** (252), `unclassified` **0.0412** (390).
- Stratum role CER: `prose` **0.0312** (488), `front_matter` **0.0491** (240), `end_apparatus` **0.0574** (256).
- Category CER: `text_image` **0.0334** (236), `raster_only` **0.0458** (716) (48 legacy category-tagged pages from the 48-set make up the remainder).

---

## 3. Gemini 3.8 Flash agreement vs Opus 5.6 on the 1,000-page set

Agreement = `100% − error rate` (`1 − CER` for character agreement, `1 − WER` for word agreement).

| Metric | Value |
|---|---:|
| **Mean character agreement (`1 − mean CER`)** | **95.74%** |
| **Length-weighted character agreement** | **95.87%** |
| **Mean word agreement (`1 − mean WER`)** | **91.35%** |
| **Median page character agreement (1 − median CER)** | **98.55%** (median CER 0.0145) |
| Per-page CER quartiles (p25 / median / p75 / p90) | 0.0035 / 0.0145 / 0.0329 / 0.0717 |

By language agreement:
- **English:** 97.01% char / 95.67% word
- **Urdu:** 96.30% char / 92.55% word
- **Hindi:** 95.09% char / 86.66% word (word-level spacing/tokenization differences inflate WER vs CER)
- **Arabic:** 94.56% char / 90.50% word (harakat/diacritic differences)

Per-page distribution:
- Character-identical to Opus (CER = 0): **142 pages (14.2%)**
- ≥98% character agreement (CER ≤ 2%): **590 pages (59.0%)**
- ≥95% character agreement (CER ≤ 5%): **841 pages (84.1%)**
- ≥90% character agreement (CER ≤ 10%): **926 pages (92.6%)**
- <90% agreement (CER ≥ 10%): **74 pages (7.4%)**; only **12 pages (1.2%)** have CER ≥ 50%.

Tail analysis (why mean 95.74% < median 98.55%):
- High-CER outliers are concentrated on **near-blank/divider pages, tiny reference strings, and watermarks** — e.g. one 1-character reference (`" "`) where Gemini emitted the page number `'۸'` (CER = 1.0 on a 1-char denominator), one literal `[UNREADABLE]` response on a page Opus read 171 chars from, and short 7–36-char end-apparatus pages where Gemini also included watermark lines (CER ~0.7). Across the other 988 pages with CER < 50%, mean CER is 0.0348 (96.5% character agreement).

Caveats:
1. **Agreement with an AI teacher, not human-verified ground truth.** Opus 5.6 references reflect model transcription conventions (harakat density, ligature normalization, page numbers/watermarks, `[BLANK]`/`[UNREADABLE]` usage); non-zero CER/WER includes stylistic divergence in both directions.
2. DeepSeek 1017 whole-page on this exact 1,000-page set scored **80.19% character agreement** and **74.75% word agreement** vs Opus 5.6, with 30 failed pages. Gemini 3.8 Flash improves character agreement by **+15.55 percentage points**.

---

## 4. The 1,000-page Opus 5.6 eval set

- Name: **`maktaba-ocr-stratified-1000-v1`** · **1,000 pages** from **994 distinct books** · **250 each `ur`, `ar`, `hi`, `en`** · superset of the 48-page set (its 48 pages and Opus labels are included unchanged).
- Strata: `lang` 250 each; `work_era` weighted target 15% early / 20% classical / 25% later / 40% unclassified (redistributed per language where era metadata is sparse); `stratum_role` ~50% prose / 25% front_matter / 25% end_apparatus; `category` ~75% `raster_only` (`vlm_ocr`) / ~25% `text_image` (page-aligned `pdftotext`).
- Provenance & S3 refs in `manifest.json`: `s3_key` (original PDF key in `usmanghani-agentfs`), `s3_prefix`, `pdf_page`/`page_no`, `page_jpeg_key`, `image_s3_key` + `image_sha256` (immutable canonical page JPEG in S3), `reference` (committed `.txt`), `reference_s3_key` + `reference_sha256`, `reference_model` (`claude-opus-5-6`, verified server-returned model).
- Live eval managers (both verified `item_count = 1000`, `reference_count = 1000`):
  - Maktaba: `https://catalog.maktaba.stream/ocr` → set **“Stratified held-out 1000 (Opus 5.6)”** (`set_id` recorded in `/data/maktaba/eval1000_publish_result.json`; `dea73ed637864a10`).
  - Alahazratnetwork (public): `https://www.alahazratnetwork.org/ocr-viewer/` → Eval sets → **“Stratified held-out 1000 (Opus 5.6)”** (paginated 60 items/page).
- S3 location: `s3://usmanghani-agentfs/eval/ocr_stratified_1000/` (`images/`, `references/`, `bundle.tar`).

---

## 5. Live production OCR performance on Gemini 3.8 Flash whole-page

Measured from `maktaba-ocr-worker@*` journals from **08:07:13 UTC to 09:45:53 UTC** on 2026-12-31:

| Metric | Verified live value |
|---|---|
| Tasks completed on Gemini 3.8 Flash | **390** (0 non-Gemini tasks since switch) |
| Pages OCR'd | **6,670 pages** (10,625,667 characters) |
| Mean throughput over completion span | **67.6 pages/min** |
| Retries in window | **0** |
| Effective OpenRouter cost | ~$0.003/page (~$20 for these 6,670 pages; balance dropped $43.56 → $17.15 on the shared `openrouter.key`, which also serves chat/other callers) |

Cost/ops note:
- At full OCR throughput (~68 pages/min), Gemini 3.8 Flash whole costs roughly **$12–13/hour** in OpenRouter credits (~8× DeepSeek's per-page cost). Workers have the **`MAKTABA_OCR_MIN_CREDITS` ($0.50)** floor so OCR pauses cleanly rather than draining the shared chat key to zero.

---

## 6. Scripts, services and reproduction

- Dataset builder: `scripts/build_stratified_1000.py` (deterministic seed `20261231`, normalized weight allocation).
- Teacher labeling: `scripts/teacher_opus_eval.py` (`claude-opus-5-6` via Anthropic OAuth from OMP `agent.db`, $0 OpenRouter teacher cost; `max_tokens` 16384, 10 attempts with `Retry-After` + backoff, manifest checkpoints).
- Model comparison harness: `scripts/compare_ocr_models.py` (`whole` and `strips4` recipes, per-page disk caching, spend cap).
- Publisher / bulk importer: `scripts/publish_eval1000.py` + `EvalStore.import_items_bulk` in `maktaba/eval_store.py` (transactional chunks of 200 items).
- Image fetcher for clones: `scripts/fetch_eval_images.py` (downloads canonical S3 JPEGs and verifies `image_sha256`).
- Orchestration & watchers: `scripts/run_eval1000_pipeline.sh`, `scripts/finish_eval1000.py`, units `deploy/maktaba-eval1000-pipeline.service` and `deploy/maktaba-eval1000-finisher.service`.

Reproduce 1,000-page model comparison (after `scripts/fetch_eval_images.py`):
```bash
python3 scripts/compare_ocr_models.py \
  --manifest eval/ocr_stratified_1000/manifest.json \
  --models google/gemini-3.8-flash,google/gemini-3.5-flash-lite,deepseek/deepseek-v4.1-flash-1017 \
  --variants whole --workers 6 --max-spend 20.0
```
