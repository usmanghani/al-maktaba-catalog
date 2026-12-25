# Simplified durable-workflow design (Temporal / DBOS on AWS)

The single-box prototype uses a SQLite queue (`queue.sqlite`) plus producer/workers/monitor so we
could start immediately. The durable version should keep only **three concepts**:

1. **Workflow** — one durable execution per unit of work (usually one book, or one source discovery)
2. **Artifacts** — immutable originals/extracted text/page images/metadata in S3
3. **Index** — catalog metadata + search index + manifest used by the reader

The custom queue table, leases, heartbeats, retry counters, and producer high-water loop should
disappear in production; the workflow engine owns those. The existing S3 layout, extraction
functions, quality gates, and reader/index schema remain.

```text
sources.json + connectors
        │
        ▼
  durable workflow engine (Temporal / DBOS)
        │   one workflow per book or discovery; retries/timeouts/signals persisted
        ├──► S3 canonical artifacts  library/<lang>/<fann>/<slug>/{book.pdf,content.txt,metadata.json}
        └──► index store             catalog + library pages + search index + manifest
                                            │
                                            ▼
                                    reader API + UI
```

## Workflow model

**`DiscoverSourceWorkflow(source_id)`** (scheduled or manually triggered):

1. `probe_source` — bounded metadata/API probes (same connectors as `maktaba/discovery.py`)
2. `parse_catalog` — normalize discovered works/editions into canonical records
3. `enqueue_books` — start `IngestBookWorkflow` for new/changed works with idempotent workflow IDs

**`IngestBookWorkflow(lang, book_id, source, expected_sha256?)`**:

1. `fetch_metadata` — resolve source URL / archive.org metadata
2. `download_original` — stream to scratch with size cap + checksum (idempotent by checksum)
3. `extract_or_ocr` — `pdftotext`/native text parser; if image-only/legacy font, child OCR workflow per page
4. `quality_gate` — script ratio, watermark/repetition/sparse-text checks
5. `upload_artifacts` — deterministic S3 keys; check existing checksum before writing
6. `commit_index` — transactional DB update + search-index upsert keyed by `(lang, book_id)`
7. `refresh_manifest` — or a scheduled reconciler rebuilds `library/index/*` from committed rows

**Idempotency and correctness**

- Deterministic workflow ID: `ingest:{lang}:{book_id}:{source_sha}`; starting the same ID returns the
  existing execution instead of creating duplicates.
- Activities/steps must be safe to retry: S3 PUTs use deterministic keys; index updates use upsert;
  DB writes use a transaction/outbox; downloads use checksums.
- Do not hold a DB transaction while downloading/OCR-ing. Long work happens inside durable
  activities/steps; metadata commits are short.
- OCR is its own child workflow/activity per page with cache keyed by file SHA; OCR failure doesn't
  discard the archived original. The local worker uses `maktaba/page_parser.py` (VLM over
  OpenRouter/OpenAI-compatible endpoint; default `qwen/qwen3-vl-30b-a3b-instruct`, alternatives
  `deepseek/deepseek-v4.1-flash-1214` or self-hosted DeepSeek-OCR via vLLM). Page JPEGs are
  written to S3 and rendered by the reader.
- Search is a separate index (`search.sqlite`, FTS5; Turbopuffer/OpenSearch/Quickwit are options for a
  multi-host setup); `index_book` is an idempotent activity/step keyed by `(lang,book_id,page)`.
- Human review/takedown is a signal/update to the workflow; no manual SQL edits.

## Temporal on AWS

**Recommended topology**

- **Temporal Cloud** (managed, AWS regions/PrivateLink) for lowest ops, or self-hosted Temporal on
  EKS/ECS with Aurora Postgres + ElastiCache. Managed Cloud is the simpler starting point.
- **Workers on ECS Fargate** (or EC2/Fargate Spot for OCR), separated by task queue:
  - `ingest-control` — light orchestration / producer-scheduler workers
  - `ingest-<source>` (or shared `ingest`) — activity workers; tune per-source concurrency
  - `ocr` — CPU-heavy workers, separate ECS service / autoscaling
- **AWS services**: S3 (private, versioned artifacts), RDS/Aurora Postgres (catalog/outbox),
  OpenSearch Serverless or Meilisearch/Typesense (search), Secrets Manager (source/API keys),
  CloudWatch (metrics/logs/alarms), ECR (worker images), VPC endpoints for S3/Secrets/CloudWatch.
- **Ingress/UI**: Vercel/CloudFront Next.js frontend + Fargate API/ALB or Lambda Web Adapter for
  read-only API once search moves out of local SQLite.

**Mapping the current queue to Temporal**

| Current SQLite prototype | Temporal equivalent |
|---|---|
| `tasks` row + status | Workflow execution + Workflow state / Search Attributes (`source`, `lang`, `stage`) |
| `claim_task` lease + `lease_until` | Activity task lease managed by Temporal + `start_to_close_timeout` |
| worker heartbeat thread | `activity.heartbeat(...)` + `heartbeat_timeout` |
| attempts + backoff | Activity `RetryPolicy` (`initial_interval`, `maximum_attempts`, non-retryable error types) |
| per-source cap 2 / archive 6 | Worker `max_concurrent_activity_task_executions` and separate task queues/rate limits per source |
| producer high-water 64 + rate window | `DiscoverSourcesWorkflow` throttled by pending-workflow count / token bucket / SQS buffer; `ALLOW_DUPLICATE_FAILED_ONLY` workflow ID reuse |
| `discover` task | Scheduled `DiscoverSourceWorkflow` / child workflows |
| queue monitor stats | Temporal UI/Visibility queries + promoted Search Attributes + CloudWatch custom metrics |
| watchdog | Infrastructure process restarts only — workflow state survives worker crashes automatically |

**Python sketch**

```python
from datetime import timedelta
from temporalio import workflow, activity
from temporalio.common import RetryPolicy

@activity.defn
async def download_original(req: IngestRequest) -> str:
    # stream with size cap, checksum, deterministic temp path; heartbeat progress
    ...

@activity.defn
async def extract_or_ocr(req: IngestRequest, original_key: str) -> Extracted:
    ...

@workflow.defn
class IngestBookWorkflow:
    @workflow.run
    async def run(self, req: IngestRequest) -> IngestResult:
        policy = RetryPolicy(maximum_attempts=3, non_retryable_error_types=["NonRetryableSkip"])
        meta = await workflow.execute_activity(fetch_metadata, req, start_to_close_timeout=timedelta(minutes=2), retry_policy=policy)
        key = await workflow.execute_activity(download_original, req, start_to_close_timeout=timedelta(minutes=15), heartbeat_timeout=timedelta(seconds=60), retry_policy=policy)
        extracted = await workflow.execute_activity(extract_or_ocr, args=[req, key], start_to_close_timeout=timedelta(minutes=30), heartbeat_timeout=timedelta(seconds=60), retry_policy=policy)
        if not extracted.quality_ok:
            return IngestResult(status="skipped", reason=extracted.reason)
        await workflow.execute_activity(upload_artifacts, args=[req, key, extracted], start_to_close_timeout=timedelta(minutes=5), retry_policy=policy)
        await workflow.execute_activity(commit_index, args=[req, meta, extracted], start_to_close_timeout=timedelta(minutes=2), retry_policy=policy)
        return IngestResult(status="done")
```

Producer replacement: a Temporal Schedule runs `DiscoverSourcesWorkflow` every N minutes; it queries
catalog/source connectors and starts book workflows. To keep the same backpressure idea, cap the
number of running `IngestBookWorkflow` executions (e.g., `limit = 64`) before starting more, or feed
an SQS queue with a visibility timeout and let Temporal workers consume; a token-bucket limiter
controls source rate.

## DBOS on AWS

**Recommended topology**

- **DBOS Transact (Python)** on ECS Fargate/EC2 workers (or DBOS Cloud managed offering) with
  **Amazon RDS/Aurora Postgres** as the durable system-of-record, S3 for artifacts, OpenSearch/
  Meilisearch for search. DBOS recovers workflows/steps from Postgres after process crashes.
- Best fit when the team wants plain Python + Postgres and a smaller operational footprint than
  running Temporal. Less rich UI/visibility/child-workflow tooling than Temporal; still durable and
  idempotent if steps are named deterministically and side effects are idempotent.

**Python sketch**

```python
from dbos import DBOS

@DBOS.step()
def download_original(req: IngestRequest) -> str:
    ...  # deterministic scratch/key; sha256; idempotent S3 put

@DBOS.step()
def extract_or_ocr(req: IngestRequest, key: str) -> dict:
    ...

@DBOS.workflow()
def ingest_book(req: IngestRequest) -> dict:
    meta = fetch_metadata(req)              # @DBOS.step
    key = download_original(req)
    extracted = extract_or_ocr(req, key)
    if not extracted["quality_ok"]:
        return {"status": "skipped", "reason": extracted["reason"]}
    upload_artifacts(req, key, extracted)   # @DBOS.step: deterministic S3 keys
    commit_index(req, meta, extracted)      # @DBOS.transaction(): Postgres/outbox row
    return {"status": "done"}
```

- Use DBOS workflow/queue concurrency controls or separate worker deployments per source to
  replicate per-source concurrency caps and rate limits.
- Store `book_workflow` state in Postgres; a transactional outbox writes index/manifest update
  jobs to S3/OpenSearch; a scheduler enqueues source discovery.
- `DBOS.workflow_id` / idempotency key = `ingest:{lang}:{book_id}:{source_sha}`; duplicate starts
  dedupe.
- Monitoring: DBOS/Postgres workflow tables + Prometheus/CloudWatch custom queries/exporters;
  watchdog remains for container/process health, not workflow state.

## Which to choose

- **Temporal Cloud** if you expect multi-machine swarms, OCR fan-out per page, human-review
  signals, long-running retries, rich UI/visibility, and multiple languages/services. It is the
  more robust production default.
- **DBOS** if you want the simplest AWS footprint: Python decorators + RDS Postgres + Fargate,
  minimal new infrastructure, and your workflows are straightforward book/OCR pipelines.
- Either way, delete the custom lease/retry/heartbeat logic from the production path. Keep the
  local SQLite queue only for this single-EC2 prototype and offline/dev runs.
