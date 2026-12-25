# Endpoint security audit + pipeline throughput estimate (2026-12-25)

## Second pass (2026-12-25, reader/sharing/agent release)

| Area | Finding | Fix |
|---|---|---|
| Request desync (critical) | The first fix covered only one response path. 401/302 redirects, OPTIONS, GET with a body and chunked bodies left bytes on a keep-alive connection that the tunnel may reuse for another visitor. Share pages also wrote two responses. | Checked in `end_headers()` for every response; raw-socket tests cover each path. |
| Sign-in | OAuth state was not bound to the browser; `next` accepted tab characters and could leave the site. | State cookie; `next` limited to printable same-site paths on server and client. |
| Tokens | A leaked token could create more tokens; a bootstrap token was stored in plain text; an invalid bearer fell back to the cookie. | Token management needs a browser session; column dropped; invalid bearer is 401. |
| Paid work | `/mcp` and `/a2a` bypassed chat limits; disconnected audio streams were not counted in the budget. | Shared limits, batch cap, budget reserved before the provider is called. |
| Heavy requests | Unbounded notebook export, unlimited rendering, unlimited shared-page views, per-page PDF downloads that could corrupt the cache. | Page caps, per-user and per-visitor limits (IPv6 by /64), one locked download per PDF, encoder and download caps. |
| Prompt injection | Text from books or copied collections could make the agent publish a collection. | Titles moved out of the system prompt; publishing from chat needs the user to press a button. |
| Privacy | Episode JSON exposed server paths; library list exposed storage keys; admin share pages showed the login name; "delete" kept the data; old file links revived on re-sharing. | All removed; delete now removes rows and files; public files are addressed through the current link. |
| Browser | No CSP or framing protection; wildcard CORS on private endpoints. | CSP without inline scripts, `X-Frame-Options`, `nosniff`, HSTS, referrer policy; CORS only on public and bearer endpoints. |

Dependencies: `pip-audit` reports only CVE-2026-137940 (Pillow `ImageMath`), which this code does not use;
no fixed release was on PyPI at the time.

Accepted: any account can share any archived book in full; limits are per process and reset on restart;
the assistant may remove items from the user's own collection without confirmation.

## Scope

Full build review of HTTP routes (GET/HEAD/POST/PATCH/DELETE/OPTIONS), static files, auth,
OAuth, sessions/collections/items, artifacts, public sharing, tokens, MCP/A2A, legacy catalog,
reader/search/download, podcast feeds/audio, service worker caching, reverse proxy tunnel.

## Findings fixed

| Area | Finding | Fix |
|---|---|---|
| Keep-alive/request smuggling class | Early POST/PATCH errors (401/403/404, disabled dev-login, invalid bearer) responded without reading request bodies; reused HTTP/1.1 connections desynced through the tunnel (`Bad request syntax` / 400/501 observed). | Track `_body_read` per request; if a mutating request has an unread body, send `Connection: close` and close the socket. Verified with invalid-bearer MCP followed by a valid call on the same connection. |
| Public share leakage | `/api/public/sessions/<slug>` returned raw artifact rows including absolute `file_path` and internal item fields. | Public JSON now projects only safe item fields and public artifact fields, no `file_path`. |
| CSRF/cross-origin | Cookie-authenticated mutations had no explicit Origin check. | Reject mutating requests whose `Origin` host differs from `Host` (browser same-origin preserved; tests cover 403). Cookies are HttpOnly, SameSite=Lax, Secure on HTTPS. |
| Abuse/limits | No rate limits on admin/dev login, token creation, chat (LLM cost), or general auth attempts. | In-memory per-IP/user sliding-window limits: login 10/5min (dev 20/5min), token create 10/min, chat 20/min; existing JSON body size caps remain (1–2 MiB) and message limit 4000 chars. |
| Browser cache leakage | Legacy service worker cached arbitrary `/api/*` GET responses in one shared cache (would cache per-user sessions/tokens/artifacts). | `sw.js` v3 caches only an allowlist of public read-only catalog APIs and skips any Request with Authorization; all `/api/sessions`, `/api/auth`, `/api/me`, `/api/tokens`, `/api/artifacts`, `/api/public` bypass cache. |
| Stale Cloudflare connector | Two connectors for `maktaba-whatsapp` tunnel: an old manual connector lacked the new `catalog.maktaba.stream` ingress and intermittently returned 404. | Killed stale connector; only the systemd service connector remains; Cloudflare cached 404s avoided with versioned `/static/assistant-v3.js`. |
| Artifact ownership | Verified private artifact route is owner-scoped; public route checks session `is_public=1` and `deleted_at IS NULL`; path confined under `MAKTABA_ARTIFACTS_ROOT`. | Unit integration tests cover cross-user session/artifact denial and public artifact access. |
| MCP/A2A auth | Legacy read-only MCP had no per-user auth; new MCP/A2A endpoints use bearer tokens. | Bearer required when supplied; new MCP user toolset scoped to token user; A2A requires bearer; task_store scoped by `user_id`; session/context IDs validated for ownership; invalid bearer returns 401. |
| Path traversal | Static/audio/artifact paths. | Traversal (`..`, encoded `%2e%2e`, backslash, absolute) rejected; unit + live checks (`/static/%2e%2e/%2e%2e/etc/passwd` → 400/404, `/audio/daily/%2e%2e/cache/...` → 404). |

## Live audit results (HTTPS `https://catalog.maktaba.stream`)

29 checks executed after fixes; all passed (28/29 on first pass, MCP keep-alive case failed
then fixed and re-verified):
- Public: `/`, `/api/health`, `/feed/ur/male.xml` (RSS metadata + audio), `/audio/daily/...`,
  `/share/<slug>`, `/api/public/sessions/<slug>`, `/.well-known/agent-card.json` → expected 200.
- Protected without session/bearer: `/api/sessions`, `/api/tokens`, `/api/me`, `/api/artifacts/...`,
  `/audio/cache/...` → 401; unknown share → 404; dev-login disabled → 404.
- Admin login: 200; `Set-Cookie` has `HttpOnly; SameSite=Lax; Secure`; default API token shown once
  and not repeated in `/api/auth/me`; token list exposes only prefix/label/timestamps.
- Session CRUD + collection item create + public share toggle + public session JSON (no file_path) + share page.
- Cross-origin POST with foreign Origin → 403.
- MCP bearer `tools/list` returns 22 tools; bearer `tools/call list_sessions` succeeds; invalid bearer → 401.
- A2A without bearer → 401; card advertises `/a2a` and bearer security scheme.
- Traversal checks blocked.

Additional automated suite: **192 tests pass** (`python3.12 -m unittest discover -s tests`),
including protocol tests (36), artifact tests (6), assistant API integration tests (auth, owner
isolation, public sharing, token rotation/revoke, MCP/A2A, LLM tool loop), and legacy tests.

## Open actions / residual risks

- Rate limits are in-process (single service instance); move to a shared store if scaled out.
- LLM/TTS calls depend on the OpenRouter key balance; per-call usage logging is in place for TTS
  (`/data/maktaba/tts-usage.jsonl`); LLM usage is limited by message count, not by cost.
- Daily podcast pre-generation now uses modern OpenRouter TTS with a $1.50/day cap and
  automatic edge-tts fallback when the cap is hit; interactive TTS is streaming/on-demand.

## Pipeline throughput estimate (after commit ccf055e + decoupling fixes)

Sample window: 2026-12-25 06:33:06Z → 06:53:51Z (20m44s), workers running with decoupled index
tasks, Meili ready marker, PDF download cache, 8-page OCR chunks for new recovery tasks.

- Completed delta: **1,580 tasks** = **4,570 tasks/hour** (~1.27/s)
  - skipped: +1,531 (mostly `skip:exists`, `skip:no_text`)
  - done: +49
  - failed: **0 increase** (1,051 → 1,051; no search/SQLite-lock failures)
- Queue at end: **18,135 queued** — `book` 8,748, `archive_file` 3,896, `ocr` 5,459, `index` 32;
  leased 31; oldest queued ~95 h.
- Recent 10m: 12 OCR completions (≈72/h); book/archive ~391 skips+6 done / 10m (~2,380/h);
  index tasks ~6/10m.
- Estimate:
  - Non-OCR (`book`+`archive_file` 12,644): ~6–10 h at the current observed mix (some tasks
    require full download/extract/upload and will be slower; if many are dead/no-text, closer to 5–6 h).
  - Index backlog (32): < 1 h (2 concurrent index tasks; Meili backlog may extend this).
  - OCR (`ocr` 5,459 queued; ~25 pages each ≈ 136k pages): current ~72/h → ~76 h (~3.2 days);
    optimistic 2–3 days if failures/skips are faster; 3–4 days realistic with retries/API limits.
  - **Overall full-queue estimate: ~3–4 days** dominated by OCR at current OCR throughput;
    non-OCR completes in roughly a working day. New recovery enqueues smaller 8-page chunks and
    can increase OCR throughput/risk spread.
- No tasks failed in the sample window; throughput is healthy after fixing the SQLite lock leak
  and decoupling Meili indexing from ingestion.
