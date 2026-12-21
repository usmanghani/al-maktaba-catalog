# Al-Maktaba ingestion infrastructure report

Date: 2026-12-21 UTC · Repo: https://github.com/usmanghani/al-maktaba-catalog

## What was launched

Detached systemd services (all enabled, `PPID=1`, survive agent/session exit):

| Unit | Role |
|---|---|
| `maktaba-catalog.service` | Catalog/reader HTTP API + UI on `127.0.0.1:8080` |
| `maktaba-queue-producer.service` | Bounded producer feeding the work queue; refreshes S3 manifest every 60s |
| `maktaba-queue-worker@1..8.service` | 8 detached ingestion consumers |
| `maktaba-queue-monitor.service` | Queue metrics HTTP on `127.0.0.1:8091` (`/stats`, `/metrics`, `/health`) + `/data/maktaba/queue-stats.json` |
| `maktaba-watchdog.timer` → `maktaba-watchdog.service` | Root watchdog every 60s; restarts failed catalog/queue/producer/monitor/worker units and verifies HTTP/queue health |
| `maktaba-ingest.slice` | cgroup controls: `MemoryHigh=5G`, `MemoryMax=6G`, `CPUQuota=180%`, `TasksMax=256` |
| `agentfs.service` | rclone S3 mount at `/data/agentfs` |
| `sync-dotfiles.timer` | settings/memory/omp snapshot sync to `usmanghani/dotfiles` |

Worker cgroup controls: `MemoryHigh=450M`, `MemoryMax=650M`, `Nice=5`, best-effort IO.

## Queue design (single-host prototype)

- Queue DB: `/data/maktaba/queue.sqlite` (SQLite WAL, `busy_timeout=30s`).
- Work task types: `book` (catalog ingest) and `discover` (planned external source probes).
- Atomic claims: `BEGIN IMMEDIATE` + correlated active-per-source count; leases 300s, heartbeats 30s, expired lease recovery, retry/backoff max 2 attempts.
- Production throttling:
  - primary: queue high-water `64` (`queued + leased`)
  - batch 24 every 5s; hard backstop 180 enqueues/min
  - fair round-robin over `(source, lang)` buckets (`ROW_NUMBER()`), verbose skip of known legacy-font/direct-scan combinations
  - per-source concurrency: 2 active normally, archive.org override 6; 8 workers total
  - disk guard: producer pauses enqueuing if `/data` free space < 10 GB
- Worker logs: `journalctl -u maktaba-queue-worker@N`; per-worker state: `/data/maktaba/queue-workers/worker-N.json`.
- Monitor: `/stats` JSON, `/metrics` Prometheus, `/health`; snapshot file `/data/maktaba/queue-stats.json`.
- Watchdog: `/data/maktaba/watchdog-state.json`; manual check `sudo python3.12 maktaba_watchdog.py --check-only`.

### Source discovery tasks added

Six planned external sources from `sources.json` are seeded as durable `discover` tasks (`priority 2000+`, `book_id=__discover__:<source>`) and completed by workers, writing bounded probe manifests to S3:

| Source | Discovery result | Manifest |
|---|---|---|
| `openiti` | 2/2 probes OK (GitHub API repo/contents) | `s3://usmanghani-agentfs/sources/openiti/discovery.json` |
| `shamela` | 4/4 probes OK (site, engine GitHub, HF text dataset, HF search) | `s3://usmanghani-agentfs/sources/shamela/discovery.json` |
| `waqfeya` | 2/2 probes OK (site + HF search) | `s3://usmanghani-agentfs/sources/waqfeya/discovery.json` |
| `huggingface_datasets` | 4/4 probes OK (shamela/waqfeya/islamic-books searches, dataset metadata) | `s3://usmanghani-agentfs/sources/huggingface_datasets/discovery.json` |
| `structured_hadith_quran` | 2/2 probes OK (Quran chapters API, hadith editions index) | `s3://usmanghani-agentfs/sources/structured_hadith_quran/discovery.json` |
| `archive_expanded` | 1/1 probe OK (archive.org advancedsearch query) | `s3://usmanghani-agentfs/sources/archive_expanded/discovery.json` |

Discovery is bounded metadata probing only; it does not bulk-download or bypass access controls. Full importers are the next step per source.

## Data layout

Canonical S3 paths (private bucket `usmanghani-agentfs`):

```text
library/<lang>/<fann>/<book-slug>/
  book.pdf          # original
  content.txt       # normalized extracted text
  metadata.json     # catalog fields, provenance, S3 keys, size, sha256, page/text stats
library/index/manifest.jsonl
library/index/categories.json
sources/<source>/discovery.json
```

Local index: `/data/maktaba/library.sqlite` (WAL; `library`, `library_pages`, `library_fts`).
Direct reader APIs: `/api/library`, `/api/reader`, `/api/reader/search`, `/api/library/search`.
`robots.txt`, `llms.txt`, and noindex headers on reader/search APIs are active.

## Snapshot at time of report

Queue and workers (live counters continue moving):

- tasks: **queued 52 · leased 9 · done 340 · skipped 1472 · failed 3**
- task types: `book` (329 done, 1436 skipped, 3 failed at earlier snapshot), `discover` **6 done, 0 failed**
- active workers: **8/8**, working 8 after archive concurrency override
- throughput last 1m (prior snapshot): **16 done + 48 skipped = 64 tasks/min**; last 5m: 52 done + 174 skipped = 226 tasks
- latency (prior snapshot): done end-to-end p50 **19.6s**, p95 **294s**; queue wait p50 **2.2s**; run p50 **2.3s**
- queue DB: 664 KB main + ~4.3 MB WAL at snapshot; total tasks 1,833; DB grows with completed history

Library / storage at snapshot:

- ingested books: **344** (`ar 162`, `en 36`, `hi 62`, `ur 84`)
- pages: 64,505; extracted chars: 120,240,042
- local `library.sqlite`: **492.6 MB** + ~30.8 MB WAL
- S3 totals: **1,058 objects / 2.63 GB**; `library/` = 1,040 objects / 2,628.3 MB; `sources/` = 6 discovery manifests / 49 KB
- `/data`: 49G total, 46G available (2% used); `/`: 8.0G, 2.8G available

## Sources: existing + planned

Existing upstream harvesters (`al-maktaba-al-basiqa/harvest/sources/*.py`): archive (72,530 records), kitabosunnat (7,663 scanned/watermark), aswajabooks (6,962), rekhta (6,176 metadata-only), ataunnabi (5,408), archivefile (5,260), dawateislami (3,913), alahazratnetwork (570), telegram (503), idara (376), gdrive (331), alahazratnet (306), islamtheworld (37), alarifeen (22), scribd (1).

Planned additions documented in `sources.json` and probed by discovery tasks: Maktaba Shamela v4, OpenITI/KITAB, Waqfeya, Hugging Face Shamela/Waqfeya datasets, structured Quran/Hadith APIs, expanded archive.org search. Content strategy: structured text first (Shamela/OpenITI/APIs), then text PDFs, then page-image OCR queue (Tesseract/PaddleOCR/cloud OCR); normalize Arabic/Urdu variants, dedupe works/editions/copies, index with FTS/search engine, keep provenance/license per source.

## Ops skills / plugins

- Agent skill: `/data/agentfs/skills/maktaba-ingest-swarm.md` (synced to dotfiles): health checks, logs, watchdog, recovery, discovery task inspection.
- omp plugin: `plugins/omp/maktaba-swarm.js` → installed at `~/.omp/agent/extensions/maktaba-swarm.js`; shows queue depth/workers/done/skipped in the omp status line from `queue-stats.json`.
- Watchdog auto-restarts inactive/failed units and checks HTTP health + queue liveness; state in `/data/maktaba/watchdog-state.json`.

## Known issues / next changes

1. **High skip ratio** (~80% of finished tasks): archive top items are often multi-file; direct scanned/legacy-font PDFs fail quality gates. Need archive metadata prefilter + OCR/page-image worker.
2. **`library.sqlite` growth**: ~1.43 MB per book (text + FTS duplication) → 492 MB for 344 books; would exhaust 46 GB `/data` around ~30k books. Before full 110k sweep: move FTS/search to OpenSearch/Meilisearch/Postgres, compress/store page text in S3, prune old queue rows. Producer disk guard pauses at 10 GB free as a safety stop.
3. **SQLite queue is single-host**: migrate to durable workflows (Temporal/DBOS on AWS) as documented in `docs/DURABLE_WORKFLOWS.md`; keep SQLite only for local prototype.
4. **S3 dual-write**: crash between S3 upload and SQLite commit can orphan objects; add pending/committed outbox + reconciliation GC.
5. **Permissions**: role lacks `DeleteObjectVersion`; cleaned orphan objects via delete markers (noncurrent versions expire after 30 days).
6. **Public access**: move to SSR metadata landing pages + signed reader tokens + WAF/Cloudflare bot management; current `/robots.txt`, `/llms.txt`, noindex headers are only a baseline. Do not expose raw S3 keys or bulk text endpoints.

## Durable-workflow simplification

See `docs/DURABLE_WORKFLOWS.md`: reduce the design to **Workflow + Artifacts + Index**; Temporal Cloud + Fargate workers (or DBOS + RDS Postgres/Fargate) owns leases, retries, timeouts, signals, heartbeats, and visibility; S3 remains canonical artifact storage; search moves to OpenSearch/Meilisearch/Postgres; reader remains a thin API/UI.
