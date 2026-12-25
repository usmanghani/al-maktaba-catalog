# Chat-first assistant, collections, auth, MCP/A2A

Live URL: **https://catalog.maktaba.stream/** (named Cloudflare tunnel ingress on the existing
`maktaba-whatsapp` tunnel; `catalog.maktaba.stream -> http://127.0.0.1:8080`, `whatomp.maktaba.stream -> 8099`).
The classic catalog/reader remains at `/classic`.

## What the assistant does

Each **agent session is a collection**. The three-panel UI has:
- **Left:** collections/sessions, new collection, profile, settings/tokens, logout, classic link.
- **Middle:** chat with the assistant about books, excerpts, notes, translations, summaries, audio/video/PDF/EPUB, and publishing.
- **Right:** the live collection artifact (items, generated artifacts, share toggle/URL, reader).

All collection mutations are made through the shared tool layer in `maktaba/agent_tools.py`
(search/read/add/update/remove/translate/transliterate/summarize/audio/epub/pdf/video/publish/list).
`maktaba/agent.py` runs an OpenRouter tool-calling loop (`MAKTABA_AGENT_MODEL`, default
`deepseek/deepseek-v4.1-flash-1214`). If the model fails, the reply lists what was already saved.

While it works, the chat shows the model's reasoning, each search and page it opens, progress, and the
reply as it is written. **Stop** ends the turn at once. Leaving or reloading the page does not: the turn
finishes on the server and the page catches up. Each reply keeps its steps under "Took n steps".

## Reader

One reader serves `/read?lang=&id=&page=`, shared collections, and the panel inside the assistant.
- **Original** shows the archived PDF page, **Text** the typeset text, **Side by side** both (wide screens).
- The PDF decides page numbers. Text comes from stored page OCR, then the PDF's own text layer, then
  archive.org's OCR (labelled as machine-read). Text that fails the quality check is not shown; the
  original page appears instead with **Transcribe this page**, which runs OCR once and keeps the result.
- `maktaba/documents.py` caches layouts in `documents.sqlite` beside the users database
  (`MAKTABA_DOCUMENTS_DB`). It can be deleted at any time and is rebuilt on demand, except that
  transcribed pages would need to be transcribed again.

## Sharing

- A share link opens a page listing every item with its cover, notes, passages, files, **Read** and
  **Original source** links. No sign-in is needed. Excerpts open only the pages that were shared;
  a book added without pages can be read in full.
- Visitors see your display name, never your email or chat. Links are unlisted (`noindex`).
- Signed-in visitors can **Save a copy** to their own account.
- Stopping sharing retires the link for good, including its files. Sharing again creates a new link.
- In chat the assistant can only propose sharing; the link is created when you press **Create share link**.

## Limits

| Setting | Default | Applies to |
|---|---|---|
| `MAKTABA_CHAT_DAILY_LIMIT` | 200 | chat messages per user per 24 hours, including A2A |
| `MAKTABA_TRANSCRIBE_DAILY_LIMIT` | 500 | transcribed pages per 24 hours, all users |
| `MAKTABA_TTS_DAILY_BUDGET_USD` | 0 (off) | estimated speech cost per UTC day |

Fixed limits: 500 collections per user, 500 items per collection, 2 GB of generated files per user,
100 generated items or translations per user per day, 20 calls per JSON-RPC batch.

## Authentication (Google OIDC)

Implemented with **google-auth 2.63.7** and **google-auth-oauthlib 1.6.0** (Apache-2.0; Google-maintained),
plus `oauthlib` 4.0.1 (BSD-3-Clause) and current `cryptography`. Research checked PyPI/GitHub advisories
at build time; Authlib was not chosen because of its dense late-2026 advisory stream and transitive
JOSE exposure.

Security properties:
- Authorization code + **PKCE (S256)**, random **state** stored server-side and single-use, **nonce** verified in ID token.
- ID token signature, issuer, audience, expiry, `email_verified`, and nonce validated by `google-auth`.
- Login sessions are random 256-bit HttpOnly cookies (`SameSite=Lax`, `Secure` on HTTPS) stored hashed in SQLite.
- Per-user API tokens are random `mkt_…` strings stored as SHA-256 hashes. The first one is created when you
  first open Settings, and each is shown once. A token cannot list, create or revoke tokens.
- Google login is disabled until credentials are configured. The existing admin Basic credentials
  work through the login gate as a local admin fallback (`/api/auth/basic-login`).

### Enable Google login

1. In Google Cloud Console create an OAuth 2.0 **Web application** client.
2. Authorized JavaScript origin: `https://catalog.maktaba.stream`
3. Authorized redirect URI: `https://catalog.maktaba.stream/auth/google/callback`
4. Fill `/data/maktaba/secrets/google_oauth.env` (permissions 600):
   ```env
   MAKTABA_GOOGLE_CLIENT_ID=...
   MAKTABA_GOOGLE_CLIENT_SECRET=...
   MAKTABA_GOOGLE_REDIRECT_URI=https://catalog.maktaba.stream/auth/google/callback
   MAKTABA_PUBLIC_BASE_URL=https://catalog.maktaba.stream
   ```
5. `sudo systemctl restart maktaba-catalog.service` and open `/`. The login gate will show **Sign in with Google**.
6. Remove/leave the admin fallback by keeping `web_auth.env` as desired; admin login is only offered when
   `MAKTABA_AUTH_PASSWORD` is configured. Development login is off unless `MAKTABA_DEV_LOGIN=1`.

## Data model (`/data/maktaba/users.sqlite`)

Tables: `users`, `auth_sessions`, `oauth_states`, `api_tokens`, `agent_sessions`,
`messages`, `collection_items`, `artifacts`, `a2a_tasks`. Artifacts live under
`/data/maktaba/user-artifacts/<user_id>/<session_id>/` and are served only through
owner-checked `/api/artifacts/<id>/content` (Range supported) or public share URLs when the session is public.

## Assistant API (cookie session or `Authorization: Bearer mkt_...`)

- `GET /api/auth/me` (public) — auth config + user
- `GET /auth/google/login`, `GET /auth/google/callback`
- `POST /auth/logout`, `POST /api/auth/basic-login` (admin fallback), `POST /api/auth/dev-login` (dev only)
- `GET/PATCH /api/me` — profile name/language/gender
- `GET/POST /api/sessions`, `GET/PATCH/DELETE /api/sessions/<id>`
- `POST /api/sessions/<id>/messages` — `{message}` -> `{reply, tool_events, stopped, session}`. With
  `Accept: text/event-stream` it streams `thinking`, `reasoning`, `text`, `text_break`, `tool_start`,
  `tool_progress`, `tool_end`, `collection`, then `done` or `error`. 409 while a turn is running.
- `POST /api/sessions/<id>/cancel` — stop the running turn
- `POST /api/sessions/<id>/items`, `PATCH/DELETE /api/sessions/<id>/items/<item_id>`
- `PATCH /api/sessions/<id> {is_public}` — start or stop sharing
- `GET /api/reader`, `/api/reader/info`, `/api/reader/search`, `/api/page-image` (`lang`, `id`, `page`, `thumb=1`)
- `POST /api/reader/transcribe` — `{lang, id, page}`
- `POST /api/shared/<slug>/copy` — save a shared collection to your account
- `GET /api/artifacts/<id>/content`
- `GET/POST /api/tokens`, `DELETE /api/tokens/<id>` (raw token returned only on POST)
- Public: `GET /share/<slug>`, `GET /share/<slug>/read/<item>`, `GET /api/public/sessions/<slug>`,
  `.../items/<item>/(info|page|image|search)`, `.../artifacts/<id>/content`
- `GET /.well-known/agent-card.json` (A2A v1.0 card)

## MCP and A2A for other agents

**MCP:** `POST /mcp` with `Authorization: Bearer <token>` selects the per-user toolset
(stateless MCP `2026-07-28` with `server/discover`, `tools/list`, `tools/call`; legacy
`initialize`/`2025-11-25`/`2024-11-05` also supported). New tools include `list_sessions`,
`create_session`, search/read/add/remove/update collection, translate/transliterate/summarize,
`generate_audio`, `generate_epub`, `generate_pdf`, `generate_video`, `publish_collection`,
`list_artifacts`; every stateful tool accepts an optional `session_id` (defaults to the user's
most recent collection). Requests without a Bearer token continue to use the legacy read-only
catalog MCP contract (still gated by Basic/session auth in production).

Example:
```sh
curl -s https://catalog.maktaba.stream/mcp \
  -H "Authorization: Bearer $MAKTABA_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_sessions","arguments":{}}}'
```

**A2A v1.0.1:** card at `/.well-known/agent-card.json`; endpoint `POST /a2a` requires
`Authorization: Bearer <token>` (and optional `A2A-Version: 1.0`). Methods: `SendMessage`,
`GetTask`, `CancelTask` (legacy `message/send`, `tasks/send`, `tasks/get`, `tasks/cancel`
aliases accepted); streaming is not advertised. Context/session id is reused when it belongs
to the token's user; otherwise the latest collection is used or a new one is created. Task
records are scoped to the user in `a2a_tasks`.

## Audio / TTS (modern provider + streaming)

Interactive TTS is configured with `MAKTABA_TTS_PROVIDER=openrouter` in
`/data/maktaba/secrets/google_oauth.env` (the systemd service loads it). Provider:
`POST https://openrouter.ai/api/v1/audio/speech` via `maktaba/speech.py`.

Voice mapping (keeps male/female voice contract from profile):
- `en`: Microsoft `microsoft/mai-voice-2.1-flash` — `en-US-Ethan` (male) / `en-US-Iris` (female)
- `hi`: same model — `hi-IN-Arjun` / `hi-IN-Kavya`
- `ur` / `ar`: Google `google/gemini-3.8-flash-tts` — `Puck` (male) / `Kore` (female), wav converted to mp3 with bundled ffmpeg (~4x cheaper than ElevenLabs, measured ~$0.0000213/char vs $0.00008/char)

- `/api/tts` (auth) synthesizes on demand and caches the MP3 by hash.
- `/api/tts/stream?text=...` or `?book_id=...&page=...` streams chunked MP3 from the provider (no full-file prebuild).
- Every call logs metadata (model/voice/lang/chars/bytes/latency/ok/est_cost_usd, never text) to `/data/maktaba/tts-usage.jsonl`; per-day spend cap is enforced via `MAKTABA_TTS_DAILY_BUDGET_USD` (catalog service 2.0, daily podcast service 1.5) with edge-tts fallback when exceeded.
- Failure falls back to legacy `edge-tts` (`MAKTABA_TTS_FALLBACK_EDGE=1`).
- Daily podcast generation (`maktaba-podcast.timer`, 03:05 UTC) now uses the same modern OpenRouter TTS provider with a **$1.50/day** cap (falls back to edge-tts when exceeded). Daily pre-generation remains only because podcast apps require stored RSS enclosures; interactive TTS is on-demand/streaming via `/api/tts/stream` with no prebuild. Estimated all-8-language/gender daily generation at ~6k chars/episode is ~$0.87/day at measured provider rates (en/hi MAI ~$15/M chars; ur/ar Gemini ~$21/M chars).
- Cost comparison measured from OpenRouter generation records: MAI Voice 2.1 Flash ~$15 per 1M chars (English/Hindi, ~0.4–0.6s for 30–40 chars), Gemini 3.8 Flash TTS ~$21.3 per 1M chars (Urdu/Arabic, ~2.0–2.6s), ElevenLabs v3 ~$80 per 1M chars (~1.3s). Qwen 3.1 TTS Flash is cheaper but publishes only one voice per language (no male/female enforcement). All selected models support streaming `stream_format: audio`; `/api/tts/stream` streams chunked audio and returns audio/mpeg or audio/wav accordingly.

## Podcast subscription feeds

Public RSS feeds (include all episodes found on disk, past and newly generated):

```
https://catalog.maktaba.stream/feed/<ur|ar|en|hi>/<male|female>.xml
```

Feeds include iTunes/Apple metadata (`itunes:author`, `itunes:image`, `itunes:category`,
`itunes:explicit`, `itunes:owner`, `itunes:type`, episode type/summary), self Atom link,
audio enclosures and deterministic GUIDs. They are served without auth; daily MP3s are public
at `/audio/daily/<lang>/<gender>/<YYYY-MM-DD>.mp3`. Subscription links are also listed in
the assistant's Settings → Daily podcast subscriptions panel.
