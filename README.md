# al-maktaba-catalog

A normalized, searchable **catalog** and **application** built around
[Al-Maktaba al-Basiqa](https://github.com/abuameerkhusraw/al-maktaba-al-basiqa)
by Abu Ameer Khusraw ([website](https://abuameerkhusraw.github.io/al-maktaba-al-basiqa/)).

The catalog indexes the upstream JSON files (updated daily by upstream's harvest) into a
local SQLite + FTS5 database and exposes it through:

- a **web UI + JSON API** (`app/server.py`, stdlib HTTP server)
- an **MCP (Model Context Protocol) stdio connector** (`mcp/server.py`) for agents

The catalog links every record to its original source page (archive.org, Telegram,
publisher/library sites, etc.); curated author profiles (school of thought, death year, known
works, aliases) come from upstream `data/authors.csv`.

On top of the catalog, `ingest_library.py` archives downloadable originals + extracted text to
S3 under language/category prefixes, stores reader metadata/pages in `library.sqlite`, and
indexes page text in `search.sqlite` (SQLite FTS5). The web app exposes
a responsive in-browser **reader + inside-book/global full-text search**. Scanned/image-only
books are handled by a dedicated **VLM OCR page-image worker** (`ocr_worker.py` +
`maktaba/page_parser.py`) that rasterizes pages, stores page JPEGs in S3, transcribes them with
an OpenRouter/compatible vision model, and indexes the OCR pages.
Library status: seeded with a **15-book pilot**, then a detached bounded queue swarm
(`maktaba-queue-producer` + `maktaba-queue-worker@1..8`) continuously ingests more books in the
background (check `/data/maktaba/queue-stats.json` or `http://127.0.0.1:8091/stats`).
The ingester is resumable/batchable; a full sweep is throttled by queue depth and per-source
concurrency rather than run as one unbounded command.

## Quick start

```sh
# 1) Build the catalog (downloads upstream JSON + authors.csv once into .cache/site-data)
python3 build_catalog.py --out catalog.sqlite

# or reuse an existing site/data directory (no re-download, add --refresh to re-fetch)
python3 build_catalog.py --data-dir /path/to/al-maktaba-al-basiqa/site/data --out catalog.sqlite

# optional: pass the curated upstream author list explicitly
python3 build_catalog.py --data-dir /path/to/al-maktaba-al-basiqa/site/data \
  --authors-csv /path/to/al-maktaba-al-basiqa/data/authors.csv --out catalog.sqlite

# 2) Run the web UI + API (reader uses /data/maktaba/library.sqlite by default)
python3 app/server.py --db catalog.sqlite --library-db /data/maktaba/library.sqlite \
  --host 127.0.0.1 --port 8080

# 3) Ingest downloadable books into S3 + extract text + index for the reader
#    (pilot: first 4 per language from direct PDF sources; requires poppler-utils + AWS profile)
python3 ingest_library.py --limit 16 --langs ur,ar,en,hi --per-bucket 1 --max-mb 20
# or ingest exact records (including archive.org single-PDF items with djvu OCR text):
python3 ingest_library.py --book-ids "fatwa-ala-hazrat-hindi,PavitrQuranHindi"

# 4) Run the MCP connector (stdio) for an agent client
python3 mcp/server.py --db catalog.sqlite
```

Requires **Python 3.9+** (standard library only) + `aws` CLI, `poppler-utils`
(`pdftotext`/`pdftoppm`), and (for VLM OCR) an OpenRouter key at
`/data/maktaba/secrets/openrouter.key` (or `OPENROUTER_API_KEY`). No pip installs required.

## Layout

| Path | Purpose |
|---|---|
| `build_catalog.py` | Downloads/reads upstream `meta.json`, `books-<lang>.json`, `sections-<lang>.json`, `authors.csv`; builds SQLite DB + FTS5 index atomically |
| `maktaba/catalog.py` | Read-only query layer: search, filters, pagination, book detail/copies + author profiles, stats, authors |
| `maktaba/library.py` | Read-only reader layer over `library.sqlite`: ingested books, paged text, page-image metadata |
| `maktaba/search.py` | Library-wide full-text search (SQLite FTS5): queries, per-book indexing, backfill CLI |
| `maktaba/page_parser.py` | Standalone VLM page-image parser program (OpenRouter / OpenAI-compatible endpoint; PDF rasterization + transcription CLI/API) |
| `ocr_worker.py` | Dedicated detached `task_type=ocr` worker: PDF → page JPEGs in S3 → VLM transcription → library/search index |
| `enqueue_ocr.py` | CLI to enqueue OCR tasks from skipped scanned books or explicit `lang:book_id` |
| `ingest_library.py` | Resumable batch ingester: downloads PDFs (direct URL or archive.org metadata), extracts text (`pdftotext` / archive `_djvu.txt`), normalizes/gates text quality, uploads originals + text + metadata to S3, indexes `library.sqlite` |
| `app/server.py` | HTTP API + static UI server (`ThreadingHTTPServer`), reader and full-text endpoints |
| `app/static/` | Vanilla JS/CSS/HTML UI (RTL aware, dark mode, clickable authors, responsive reader with page nav, font controls, in-book search, global full-text search) |
| `mcp/server.py` | MCP stdio JSON-RPC server exposing catalog tools to agents |
| `tests/test_catalog.py` | Regression tests for builder, queries, HTTP API, MCP protocol |

## Catalog database

Built from upstream record arrays:
`[id, title, author, fann, maslak, century, work_key, downloads, year, source, alt_title, source_label, ...]`

- Deduplicated per language by record `id` (keeps the row with more downloads).
- Optional tail fields are normalized: Telegram adds `channel_title`, `size`; site sources add
  `page`, `pdf`, `cover`, `reader`.
- Curated author profiles from upstream `data/authors.csv` populate an `authors` table
  (`display` primary key, `maslak`, `death_hijri`, pipe-separated `works` and `variants`);
  authors API/MCP/UI expose death year, school of thought, known works, aliases, and books.
- Computed source URL when `page` is absent: Telegram `tg:<channel>/<post>` → `https://t.me/<channel>/<post>`;
  archive/idara/archivefile → `https://archive.org/details/<id>`.
- Tables: `books` (one row per record), `sections` (darsiyat / makhtutat / taaruf),
  `languages` (upstream per-language metadata), `authors` (curated author list),
  `meta` (built_at, upstream updated, attribution),
  `books_fts` (FTS5 over title, author, alt_title, source_label, book_id with
  `unicode61 remove_diacritics 2` for Arabic/Urdu search).
- Indexes on `(lang, downloads/fann/maslak/century/source/work_key/author)`.

Current upstream size (2026-12-19): 110,058 records across `ur` (54,670), `ar` (41,262),
`en` (12,531), `hi` (1,595) + 129 curated author profiles; catalog DB ~107 MB, build ~7 s.

## Library & S3 layout

Downloadable originals and extracted content are stored in the existing agentfs bucket
(`s3://usmanghani-agentfs`, the only bucket the instance role is scoped to; it is also mounted at
`/data/agentfs`):

```text
library/<lang>/<fann>/<sanitized-book-id>-<sha1-8>/
  book.pdf          # original downloaded file
  content.txt       # normalized extracted text
  metadata.json     # catalog metadata, source URL, S3 keys, sizes, sha256, page/text stats
library/index/manifest.jsonl   # index of every ingested book (one JSON object per line)
library/index/categories.json  # counts by language/category
```

Local index: `/data/maktaba/library.sqlite` (not required to be uploaded; rebuildable from S3
manifest/objects). Tables: `library` (metadata + S3 keys + sha256 + page/text stats) and
`library_pages` (page text). Full-text search lives beside it in `search.sqlite`, one row per page, with
Arabic/Urdu letter variants and vowel marks folded. It can always be rebuilt from `library.sqlite`.
- Page images for VLM OCR books: `library/<lang>/<fann>/<slug>/pages/page-0001.jpg`
  (served by `/api/page-image` and rendered above OCR text in the reader).
- Search commands:
  ```sh
  python3 -m maktaba.search status         # how many books are indexed and current
  python3 -m maktaba.search backfill       # index every new or changed book
  python3 -m maktaba.search query "prayer" --lang en
  python3 -m maktaba.page_parser check-config
  python3 -m maktaba.page_parser parse-pdf book.pdf --pages-dir /tmp/pages --max-pages 5
  python3 enqueue_ocr.py --book-id ar:<book_id>
  ```

Text extraction rules:
- direct PDFs: `pdftotext -enc UTF-8`; `kitabosunnat` RTL font streams are reversed back to
  logical order; bidi control characters stripped.
- archive.org single-PDF items: original PDF + archive.org OCR, preferring OCR text when
  the PDF text layer is missing or fails script-quality checks (e.g. legacy Hindi fonts). Pages come from
  `_djvu.xml` when its page count equals the PDF's; otherwise the text is stored in chunks with
  `page_aligned=0`, and search results for it carry no page number.
- quality gates skip watermark-only/repetitive PDFs, sparse text layers (<180 chars/page), and
  non-Devanagari Hindi gibberish; skipped records are not uploaded.
- scanned/image-only books: `ocr_worker.py` rasterizes PDF pages (`pdftoppm`, 150 DPI/1400px),
  uploads page JPEGs to `library/.../pages/page-NNNN.jpg`, transcribes pages via
  `maktaba/page_parser.py` (VLM on OpenRouter or OpenAI-compatible DeepSeek-OCR endpoint),
  stores `content_source='vlm_ocr'` and indexes the OCR text for library-wide search.
- pilot currently prefers proven text sources: `dawateislami` (Arabic), `alahazratnetwork`
  (English), archive.org OCR (Urdu/Hindi); image-only/legacy-font scans are routed to the
  dedicated VLM OCR worker (queued; activates when OpenRouter key is configured).
- resumable: existing `(lang, book_id)` rows are skipped; `--replace` re-ingests.
- continuous full-catalog sweep is handled by the detached bounded queue services below
  (high-water 64 queued+leased, max 60 enqueues/min, 2 active tasks per source, 8 consumers).
  Manual bounded batches remain available via `--limit` / `--langs` / `--sources` / `--book-ids`.
  Restricted sources (Rekhta/Telegram/Scribd) are skipped; scanned/watermark-only sources wait for
  an OCR/page-image worker.

## Background ingestion swarm (detached systemd services)

The local queue is `/data/maktaba/queue.sqlite` (SQLite WAL) and survives agent/process exits because all
components run as enabled systemd services (`deploy/`):

- `maktaba-queue-producer.service` — bounded producer: primary throttle is queue depth
  (`queued+leased < 64`, high-water); batches of 24 every 5s, hard rate backstop 180 enqueues/min,
  fair round-robin across `(source, lang)` buckets. It refreshes the S3 manifest/categories every 60s.
- `maktaba-queue-worker@1..8.service` — 8 detached consumer workers; atomic leases
  (300s) + 30s heartbeats, per-source concurrency cap 2, retry with exponential backoff (max 2
  attempts), state snapshots in `/data/maktaba/queue-workers/worker-N.json`.
- `maktaba-search-reindex.service` — brings `search.sqlite` up to date with the library. Workers index each
  book as it changes; run this to build the index from scratch or to catch up.
- `maktaba-realign.service` + daily `.timer` — `realign_library.py` rewrites books whose text was stored in
  fixed-size chunks so that page numbers match the PDF. Safe to stop and restart. Progress:
  `journalctl -u maktaba-realign`; done books have `library.page_aligned=1`; books that cannot be aligned
  are listed with a reason in `realign_failures` (`--retry-failed` tries them again).
- `maktaba-ocr-worker@1..2.service` — dedicated VLM OCR/page-image workers; they wait for
  OpenRouter config instead of burning tasks until `/data/maktaba/secrets/openrouter.key` exists.
  Default model `qwen/qwen3-vl-30b-a3b-instruct` (open-weights multilingual VLM on OpenRouter);
  switch with `MAKTABA_OCR_MODEL=deepseek/deepseek-v4.1-flash-1214` or an OpenAI-compatible
  self-hosted DeepSeek-OCR endpoint (`MAKTABA_OCR_BACKEND=openai-compatible`,
  `MAKTABA_OCR_BASE_URL=http://host:8000/v1`).
- `maktaba-queue-monitor.service` — metrics HTTP server on `127.0.0.1:8091`:
  - `GET /stats` JSON: queue depth, leases, latencies (p50/p95 end-to-end, wait, run), throughput
    (1m/5m/15m/1h), per-source/per-language counts, worker heartbeats, recent errors
  - `GET /metrics` Prometheus exposition (`maktaba_queue_*`)
  - `GET /health`
  - writes `/data/maktaba/queue-stats.json` and logs a summary every 30s to journald.
- Resource control: `maktaba-ingest.slice` (`MemoryHigh=5G`, `MemoryMax=6G`, `CPUQuota=180%`,
  `TasksMax=256`); each worker `MemoryHigh=450M`/`MemoryMax=650M`, `Nice=5`, best-effort IO.
- `maktaba-watchdog.timer` → `maktaba-watchdog.service` (root, every 60s): restarts inactive/failed
  units, checks catalog/monitor HTTP health and queue liveness, state `/data/maktaba/watchdog-state.json`.
- Planned external sources in `sources.json` are seeded as `task_type=discover` tasks
  (`__discover__:<source>`) which write bounded probe manifests to `s3://.../sources/<source>/discovery.json`.
- omp plugin `plugins/omp/maktaba-swarm.js` (copied to `~/.omp/agent/extensions/`) shows queue/worker
  status in the status line; agent skill `maktaba-ingest-swarm` documents checks and recovery.
- OCR eval set + benchmark: `eval/ocr_benchmark/` (8 real library pages + refs, manifest with S3
  keys/PDF pages) and `benchmark_ocr.py` (CER/WER, latency, actual OpenRouter usage/cost, Pareto
  frontier + top-two selection; requires OpenRouter key). Run `python3 benchmark_ocr.py`.
  Results committed in `eval/ocr_benchmark/results/latest.{json,md}`:
  quality leader **`deepseek/deepseek-v4.1-flash-1017`** (CER 0.1342, $0.0007/page) and runner-up
  **`deepseek/deepseek-v4.1-flash-1214`** (CER 0.2205). OCR workers use
  `deepseek/deepseek-v4.1-flash-1017` with `max_tokens=16384`, `reasoning_effort=none` and
  **4-strip 2x preprocessing** (`--strips 4`). Validated on a 48-page held-out stratified set
  transcribed by Opus 5.6 (`eval/ocr_stratified/`): mean CER fell 0.3095 → 0.1564 (−49.5%), mean
  WER 0.3724 → 0.2294, failed pages 2 → 0. OpenRouter spend for teacher labeling was $0 (uses the
  harness Anthropic OAuth login via `scripts/teacher_opus_eval.py`).
  Production OCR worker model (switched after 48-page held-out eval):
  - `maktaba-ocr-worker@` runs **`google/gemini-3.8-flash` whole-page** (`--strips 1`,
    `--reasoning-effort low`, `--max-tokens 16384`). Gemini rejects `reasoning_effort="none"` with HTTP 400
    (`Reasoning is mandatory`); `"low"` yields 0 reasoning tokens. `MAKTABA_OCR_PROVIDER` is unset so
    requests are not pinned to DeepInfra. On the 48-page Opus set, Gemini 3.8 Flash whole-page scored
    mean CER 0.0378 / WER 0.0897 / 0 failed pages vs DeepSeek 1017 4-strip 0.1711 / 0.2435 ($0.00313/page vs $0.00065).
  - DeepSeek strip fallback recipe (`--strips 4 --reasoning-effort none --model deepseek/deepseek-v4.1-flash-1017`,
    `MAKTABA_OCR_PROVIDER=DeepInfra`): per-strip output capped at 2,048 tokens, non-repetitive truncated
    text salvaged (`_looks_repetitive`), `[BLANK]`/`[UNREADABLE]` strips omitted without failing other strips.
  - `payload.incremental=True` OCR saves `library_pages` per missing-only sub-batch and skips
    already non-empty pages on retry, uploading to S3 once per task. The worker pauses at
    `MAKTABA_OCR_MIN_CREDITS` (default $0.50) so OCR never drains the shared chat key to zero.
  - `payload.incremental=True` OCR saves `library_pages` per missing-only sub-batch and skips
    already non-empty pages on retry, uploading to S3 once per task. The worker pauses at
    `MAKTABA_OCR_MIN_CREDITS` (default $0.50) so OCR never drains the shared chat key to zero.
- Copyability eval set + benchmark: `eval/ocr_copyability/` (7 real pages across
  `text_image` and `raster_only` books with page JPEGs, stored references and S3/PDF
  manifest refs) and `benchmark_copyability.py`. It checks PDFium (Chrome) and optional
  MuPDF extraction of generated searchable PDFs against stored text. Root fix: searchable
  PDFs must write bidi visual-order text (`python-bidi`) with per-script fonts; original
  PDFs had 0/7 good text layers (mean CER 0.64) and the old generated PDFs copied reversed.
  After the fix: 7/7 copyable (PDFium mean CER 0.0018, MuPDF 0.0121). Run
  `python3 benchmark_copyability.py`; results in `eval/ocr_copyability/results/latest.{json,md}`.
  Note: recognition accuracy and copyability are separate; the earlier OCR benchmark shows
  Arabic/Urdu CER ~24–26% vs English/Hindi ~0.6–3.8%.
- Daily index maintenance: vendored upstream harvester in `harvest/` + `data/`, `refresh_index.py`
  (validate, shrink guard, atomic catalog rebuild, S3 snapshot), GitHub workflow
  `.github/workflows/daily-harvest.yml`, and local `maktaba-index-refresh.timer` (02:17 UTC).
- Architecture: `docs/INFRA_REPORT.md` (launch/ops/data/source/stat report) and
  `docs/DURABLE_WORKFLOWS.md` (simplified Temporal/DBOS-on-AWS design).

Inspect independently:
```sh
systemctl status 'maktaba-queue-worker@*' maktaba-queue-producer maktaba-queue-monitor
sudo journalctl -u maktaba-queue-producer -f
sudo journalctl -u 'maktaba-queue-worker@*' -f
curl -s http://127.0.0.1:8091/stats | jq .
curl -s http://127.0.0.1:8091/metrics
cat /data/maktaba/queue-stats.json | jq '{queue_depth, counts, throughput, latency_seconds, workers: .workers.active}'
python3 queue_monitor.py --once --text
```

Source registry: `sources.json` lists current upstream sources (with counts/notes/skip decisions) plus
planned connectors (Shamela/Shamela v4, OpenITI, Waqfeya, Hugging Face datasets, structured
Quran/Hadith APIs, expanded archive.org search). Producer skips `kitabosunnat` (watermark-only
scans), Rekhta/Telegram/Scribd (no direct files/restricted) and known legacy-font source/language
combinations until dedicated OCR/source workers are added.

## HTTP API

| Endpoint | Parameters | Notes |
|---|---|---|
| `GET /api/health` | — | status, book count, catalog update date |
| `GET /api/stats` | — | upstream metadata, language counts, `authors_curated` |
| `GET /api/languages` | — | ordered language list with labels/counts |
| `GET /api/filters?lang=ur` | `lang` | available fann / maslak / century / source / section values with counts |
| `GET /api/books` | `lang` (default `ur`), `q`, `fann`, `maslak`, `century` (int or `none`), `source`, `section`, `author`, `sort` (`relevance`, `downloads`, `title`, `newest`, `oldest`, `century`), `limit` (1–200, default 30), `offset` | Returns `{total, limit, offset, sort, books:[...]}`; `q` uses FTS5 prefix search over title/author/alt_title/source_label/id |
| `GET /api/book?lang=ur&id=<book_id>` | `lang`, `id` | One record plus `copies` (same `work_key`), `url`, and curated `author_info` if available |
| `GET /api/authors?lang=ur&q=&limit=` | `lang`, `q`, `limit` (1–500) | Authors with counts + curated `maslak`/`death_hijri`/`works`/`variants`; `q` matches display name or aliases |
| `GET /api/author?lang=ur&name=<display or variant>` | `lang`, `name`, `limit` (1–200), `offset` | Curated author profile + their books in that language (variant lookup resolves to canonical display name) |
| `GET /api/library?lang=ur&limit=` | `lang`, `limit` | Ingested/readable books from `library.sqlite` (metadata, S3 keys, page/text stats) |
| `GET /api/reader?lang=ur&id=<book_id>&page=1` | `lang`, `id`, `page` | One reader page + book metadata, `page_count`, `has_prev`/`has_next` |
| `GET /api/reader/search?lang=ur&id=<book_id>&q=` | `lang`, `id`, `q` | In-book search returning matching pages + snippets |
| `GET /api/library/search?q=&lang=&limit=` | `q`, `lang`, `limit` | Cross-book full-text search (snippets with `⟦...⟧` markers); `page` is null when a book's text is not stored by PDF page |
| `GET /api/page-image?lang=&id=&page=` | `lang`, `id`, `page` | Serves stored OCR page JPEG (VLM-OCR books only; private originals stay in S3) |

Each book includes `uid`, `lang`, `book_id`, `title`, `author`, `fann`, `maslak`, `century`,
`work_key`, `downloads`, `year`, `source`, `alt_title`, `source_label`, `channel_title`, `size`,
`page`, `pdf`, `cover`, `reader`, computed `url`, plus `readable` (true when ingested in
`library.sqlite`). `/api/stats` adds `library_books`.

Example:

```sh
curl "http://127.0.0.1:8080/api/books?lang=ur&q=%D9%86%D9%85%D8%A7%D8%B2&fann=fiqh&limit=5"
```

## MCP tools

The MCP server speaks newline-delimited JSON-RPC 2.0 on stdio and implements
`initialize`, `tools/list`, `tools/call` (plus `ping`/`shutdown`):

- `search_books` — same filters as `/api/books` (`q`, `lang`, `fann`, `maslak`, `century`, `source`, `section`, `author`, `sort`, `limit`, `offset`)
- `get_book` — `{lang, book_id}` → record + copies + `author_info`
- `get_stats` — catalog metadata/summary (including `authors_curated`)
- `list_filters` — `{lang}` → filter values with counts
- `list_authors` — `{lang, q, limit}` → authors with counts + curated metadata
- `get_author` — `{name, lang, limit, offset}` → author profile (maslak, death_hijri, works, variants) + books

Example client config (Claude Desktop / MCP-capable agent):

```json
{
  "mcpServers": {
    "al-maktaba-catalog": {
      "command": "python3",
      "args": ["/path/to/al-maktaba-catalog/mcp/server.py", "--db", "/path/to/catalog.sqlite"]
    }
  }
}
```

## Private access (VPN / SSH)

The catalog server is bound to **127.0.0.1:8080** only; no public tunnel or
0.0.0.0 listener is used. From a machine with SSH access, open a local forward:

```sh
ssh -N -L 8080:127.0.0.1:8080 ec2-user@18.189.186.58
# then browse http://localhost:8080/
```

The SSH service is the only exposed entry point. `robots.txt`/`llms.txt` are served
at `/robots.txt` and `/llms.txt`; both are updated for the reader, audio, MCP, and
plugin endpoints.

## Bulk library ingestion

The catalog contains **110,058** records. **102,673** have a direct PDF or
archive.org item (including kitabosunnat and legacy-font sources) and are eligible
for own-copy ingestion; the remaining **7,385** are metadata-only source records
(Rekhta, Telegram, Idara, Scribd, and a few records without a downloadable file)
that need separate source connectors.

`queue_producer.py` now reserves **500** pending normal catalog tasks and leaves
the rest of the 1,000-task queue for recovery/OCR tasks (so recovery cannot starve
catalog ingestion). 12 ingestion workers (archive concurrency 12, per-source 4) and
4 chunked OCR workers run under systemd. The continuous recovery producer refills
the queue for too-large, Drive, archive multi-file, and OCR work. All sources with
a downloadable file are included by default; legacy-font/archive items that fail
text extraction are picked up by OCR recovery.

### Internal queue request endpoint (not public)

For internal operators only, `queue_producer.py` serves a **loopback-only** admin
service at `http://127.0.0.1:8092`:
- `POST /request` JSON `{ "lang": "ur", "book_id": "...", "priority": "head" }`
- `GET /request?lang=ur&book_id=...`
- `GET /health`

It enqueues the book at head priority (10000), dedupes against existing/library
tasks, and returns `queued|processing|readable|skipped|failed`. The website/frontend
does **not** expose or proxy this endpoint; there is no public request-book API.

## AI tools, plugins, mobile PWA & podcast

- **MCP**: HTTP JSON-RPC at `POST /mcp`, manifest at `/.well-known/mcp.json`,
  discovery at `/api/mcp/discover`; stdio server `mcp/server.py`; discovery CLI:
  `python3 mcp/discover.py --base-url http://127.0.0.1:8080 --list`. Tools include
  catalog search/lookup, library search/book/page, daily reading, podcast episodes,
  and NotebookLM export.
- **ChatGPT / OpenAI tools**: OpenAPI 3.1 at `/openapi.json` and manifest at
  `/.well-known/ai-plugin.json` (templates in `plugins/chatgpt/`).
- **Claude**: `plugins/claude/README.md` and `claude_desktop_config.example.json`
  for stdio or private HTTP/MCP connector setup.
- **NotebookLM**: `GET /api/notebook/export?format=markdown|json&lang=&book_id=&limit=`.
- **Mobile PWA**: installable app at `/` with `manifest.webmanifest`, `sw.js`,
  offline page, daily reading, audio player, profile/gender selector, and own-copy
  reader. See `docs/PLUGINS_AND_APPS.md` for app ideas and setup.
- **Audio/podcast**: daily **audiobook-style** episodes in `ur/ar/en/hi` for both `male`
 and `female` voices, generated by `generate_podcast.py` (`maktaba-podcast.timer`, 03:05 UTC).
 Each episode is a continuous cleaned multi-page excerpt (no page breaks, page numbers, or
 running headers), not a page-by-page reading. RSS feeds: `/feed/<lang>/<male|female>.xml`;
 audio served from `/audio/...`. The reader's Listen button narrates continuous multi-page
 chunks via `/api/tts?book_id=...&page=...&pages=3`. `POST /api/profile` sets the browser
 profile gender; server TTS enforces male voices for male profiles and female voices for
 female profiles.
- **Typography & UI**: custom editorial redesign (LTR app chrome; RTL only for book content)
 with local fonts: Amiri Naskh for Arabic, Jameel Noori Nastaleeq for Urdu, Noto Sans
 Devanagari for Hindi (with Amiri fallback for Arabic phrases). Fonts live in
 `app/static/fonts/` and are served with proper MIME types; service worker cache bumped.
- **Readability quality filter** (`maktaba/text.py`): cleans pages (drops page numbers,
 URLs, repeated running headers, symbol noise), detects wrong-script/mislabeled text,
 Arabic/Urdu variant mismatch, OCR gibberish and noisy symbol/digit density. Daily
 audiobook selection prefers VLM OCR text, then pdftotext, then djvu OCR, and skips
 garbled pages/books; reading API returns cleaned page text and a friendly warning when a
 page's text layer is unusable instead of showing mojibake.

## Skipped-task recovery pipeline

`recover_skipped.py` reads skipped/failed queue rows and creates bounded recovery
tasks while keeping the original rows untouched as provenance:

- `too_large`: new task with payload `max_mb` (hard cap 200 MB), streamed download.
- `drive`: Drive links resolved via `drive.usercontent.google.com` / confirmation forms;
  attempts alternate catalog copy with the same `work_key` before queueing.
- `ocr`: chunked OCR task payload (`page_chunk=25`); each chunk is stored in `library_pages`
  and automatically enqueues the next page-range task until the whole PDF is OCR'd.
- `archive_multi`: fetches archive.org metadata; one PDF -> book task with `archive_pdf`;
  multiple PDFs -> one `archive_file` task per `(archive_item, filename)` with synthetic
  `archivefile:<lang>:<item>:<hash>` book ids.
- `exists`: marked `recovered_existing`; no fetch.

Provenance tables in `queue.sqlite`: `recovery_links` (original_task_id -> target_task_id,
group, action, live outcome) and `recovery_archive_files` (deferred archive files).
Run bounded recovery once:
```sh
python3 recover_skipped.py --all --ocr-limit 20 --archive-metadata-limit 20 --max-queue-depth 400
python3 recover_skipped.py --report
```
The recovery producer is a continuous background service (`maktaba-recovery.service`,
`--watch`): every 15s it scans skipped/failed tasks and refills the recovery queue up to
400 pending, keeping the OCR queue target at 8 queued/leased OCR tasks while throttling
archive metadata/file resolution and applying provenance links. It is monitored by the
watchdog. Install/start:
```sh
sudo cp deploy/maktaba-recovery.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now maktaba-recovery.service
```
Run a one-shot cycle any time with `python3 recover_skipped.py --all`; inspect with
`python3 recover_skipped.py --report`.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

Tests build small fixture catalog + library databases (including Urdu/Arabic search, dedupe,
optional fields, filters, pagination, validation, curated authors/variants, source URLs, paged
reader/in-book search/full-text search) and exercise the query layers, HTTP API over a real
socket, queue leases/retry/throttling/stats, text quality gates, and the MCP server over stdio.
Current suite: 66 tests (`tests/test_catalog.py`, `tests/test_queue.py`, `tests/test_search.py`, `tests/test_benchmark.py`, `tests/test_recovery.py`, `tests/test_harvest.py`, `tests/test_refresh_index.py`).

## Chat feedback & continuous improvement

On both Maktaba and Alahazratnetwork chat, every assistant turn has **Good / Bad** buttons and
**Suggest answer** (freeform comment + ideal answer text). A **Feedback** button in the sidebar
opens the feedback manager:

- Import feedback from a chat link (e.g. `https://www.alahazratnetwork.org/chat/?c=…`) plus a specific
  question and a good answer. Original question/answer are only auto-pulled from sessions the user
  owns or that are public; private sessions are never leaked to other users.
- Browse/filter collected feedback; admins (`MAKTABA_ADMIN_EMAIL` or `MAKTABA_ADMIN_EMAILS`) can
  mark items `approved` to share them with all users and download JSONL/JSON datasets.
- Personalization loop: `AccountStore.feedback_examples_for()` retrieves relevant preferred-answer
  examples for the current question (user's own non-archived entries + admin-approved entries) and
  adds them to the assistant's context as style/factual references.

Endpoints: `GET/POST /api/feedback`, `PATCH/DELETE /api/feedback/<id>` plus POST-safe subroutes
`POST /api/feedback/<id>/update` and `/delete` (for WAFs that block PATCH/DELETE), and
`GET /api/feedback/export?format=jsonl|json` (JSONL emits `{messages: [user, assistant], metadata}`
training examples for entries with a non-empty `suggested_answer`). Stored in `turn_feedback` in
`users.sqlite` via `AccountStore`.

## OCR viewers & eval-set manager

- Maktaba: `/ocr` (signed-in), data from `/api/ocr-viewer/data` (built by
  `scripts/build_ocr_viewer_maktaba.py` and refreshed by `maktaba-ocr-viewer.timer` every 15 min) and
  per-book page detail from `/api/ocr-viewer/book`. Eval-set APIs are under `/api/eval/*`, backed by
  `maktaba/eval_store.py` at `MAKTABA_EVAL_STORE_DIR` (default `/data/maktaba/ocr-eval`).
- Alahazratnetwork: `https://www.alahazratnetwork.org/ocr-viewer/` (also `/ocr-viewer` on the site).
  Viewer data and eval-set reading, images, and JSON/ZIP export are public; mutations require
  `X-Eval-Admin-Key` matching `EVAL_ADMIN_KEY` in `~/.config/alahazrat-chat/env` (leave it in session
  storage via the "Eval admin key" button in the UI). PHP bridge `eval_api.php` lives alongside the
  viewer on DreamHost and calls `scripts/eval_store_cli.py` (shared `EvalStore` with MySQL
  `library_pages` text lookup and `pdftoppm` rendering). Write actions use plain POST operation
  routes (`/update`, `/delete`) so WordPress/nginx method blocks and `rocket-nginx` microcaching
  cannot serve stale or 405/418 responses.

## Data source & attribution

Catalog data: **Al-Maktaba al-Basiqa** by Abu Ameer Khusraw —
<https://github.com/abuameerkhusraw/al-maktaba-al-basiqa> and
<https://abuameerkhusraw.github.io/al-maktaba-al-basiqa/>.
Author profiles derive from upstream `data/authors.csv`. The upstream project does not declare
a license; this repo contains code, an index of links/metadata, and an ingestion pipeline.
Downloaded originals/extracted text live in S3 (private bucket); rights to books remain with
their authors/publishers. Full-catalog bulk download/redistribution should respect source terms
and applicable copyright.
