# Plugins, Apps & Integrations

Al-Maktaba al-Basiqa ships with three integration surfaces on top of the web UI:

1. **OpenAPI 3.1 + ChatGPT GPT Actions** — `plugins/chatgpt/openapi.json`
2. **MCP (Model Context Protocol)** — stdio (`mcp/server.py`) and streamable HTTP (`POST /mcp`)
3. **NotebookLM source export + daily podcast RSS + installable PWA**

All manifests use the `__BASE_URL__` placeholder. The backend replaces it with
the runtime public base URL (derived from `Host` + `X-Forwarded-Proto`, or
`https` for `*.trycloudflare.com`) when serving:

| URL | Contents |
| --- | --- |
| `GET /openapi.json` | OpenAPI spec with `servers[0].url` set to the live base URL |
| `GET /.well-known/ai-plugin.json` | Legacy ChatGPT plugin manifest |
| `GET /.well-known/mcp.json` | MCP manifest/endpoint discovery |
| `GET /api/mcp/discover` | JSON summary (`name`, `endpoint`, `transport`, `tools`) |

---

## 1. ChatGPT GPT Actions (OpenAPI)

1. Start the service (or expose it with a quick tunnel). Note the public base URL.
2. In ChatGPT create a new GPT and open **Configure → Actions → Create new action**.
3. Paste the schema from `GET __BASE_URL__/openapi.json` (or import
   `plugins/chatgpt/openapi.json` and let the server substitute `__BASE_URL__`).
4. Authentication: **None**.
5. Save. Useful actions to try:
   - `searchBooks` — `/api/books?lang=ur&q=نماز`
   - `getDailyReading` — `/api/daily?lang=ur`
   - `readLibraryPage` — `/api/reader?lang=ur&id=<book_id>&page=1`
   - `exportNotebookBundle` — `/api/notebook/export?lang=ur&book_id=<book_id>&format=markdown`
   - `synthesizeAudio` — `/api/tts?lang=ur&book_id=<book_id>&page=1`

The legacy manifest `plugins/chatgpt/ai-plugin.json` is available at
`/.well-known/ai-plugin.json` for older plugin-style clients (`schema_version: v1`,
`auth.type: none`, OpenAPI URL `__BASE_URL__/openapi.json`).

---

## 2. Claude / MCP

### Local stdio

Copy `plugins/claude/claude_desktop_config.example.json` into your Claude Desktop
configuration and adjust paths if needed:

```json
{
  "mcpServers": {
    "al-maktaba": {
      "command": "/usr/bin/python3.12",
      "args": ["/data/work/al-maktaba-catalog/mcp/server.py"],
      "env": {
        "MAKTABA_DB": "/data/maktaba/catalog.sqlite",
        "MAKTABA_LIBRARY_DB": "/data/maktaba/library.sqlite"
      }
    }
  }
}
```

The stdio server speaks newline-delimited JSON-RPC 2.0 and preserves the original
catalog tools while adding library/audio/notebook tools.

### Remote MCP connector (streamable HTTP)

1. Check discovery:
   ```bash
   curl -s __BASE_URL__/.well-known/mcp.json | jq .
   ```
2. Add a custom connector in Claude with URL `__BASE_URL__/mcp`
   (transport: streamable HTTP, auth: none).
3. Use the stdlib CLI to browse and call tools:
   ```bash
   # Discover endpoint from /.well-known/mcp.json, then list tools
   python3 mcp/discover.py --base-url __BASE_URL__ --list

   # Or target /mcp directly
   python3 mcp/discover.py --url __BASE_URL__/mcp --list

   # Call a tool
   python3 mcp/discover.py --base-url __BASE_URL__ \
     --call get_library_page \
     --args '{"lang":"ur","book_id":"<book_id>","page":1}'

   python3 mcp/discover.py --base-url __BASE_URL__ \
     --call export_notebook \
     --args '{"lang":"ur","book_id":"<book_id>","format":"markdown"}'
   ```

See `plugins/claude/README.md` for the full Claude Desktop walkthrough.

### MCP tool catalog

| Tool | Purpose |
| --- | --- |
| `search_books` | Catalog search with filters |
| `get_book` | Single catalog record + related copies |
| `get_stats` | Catalog metadata and totals |
| `list_filters` | Filter values/counts for a language |
| `list_authors` | Author list with counts |
| `get_author` | Curated author profile and works |
| `search_library` | Full-text search inside ingested library pages |
| `get_library_book` | Metadata for an ingested book |
| `get_library_page` | Page text + navigation metadata |
| `get_daily_reading` | Deterministic daily reading for a language/date |
| `list_podcast_episodes` | Generated daily podcast episodes |
| `export_notebook` | Markdown/JSON NotebookLM source bundle |

JSON-RPC methods supported by `POST /mcp`: `initialize` (protocolVersion
`2024-11-05`), `notifications/initialized`, `ping`, `tools/list`, `tools/call`,
`resources/list`, `resources/read`; unknown methods return `-32601`.

---

## 3. NotebookLM import

NotebookLM accepts text/PDF/Markdown sources. Export library content as a single
Markdown bundle (titles, authors, page headers and page text) and upload it as a
source. The simplest URL is `/api/notebook/export?format=markdown` (optionally
add `lang=ur`, `book_id=<id>`, `q=<filter>`, and `limit=<n>`):

```bash
# One book
curl -s "__BASE_URL__/api/notebook/export?lang=ur&book_id=<book_id>&format=markdown" \
  -o notebook_source.md

# A language selection (limit = max books, default 50)
curl -s "__BASE_URL__/api/notebook/export?lang=ar&limit=10&format=markdown" \
  -o notebook_ar.md

# JSON bundle with structured books/pages
curl -s "__BASE_URL__/api/notebook/export?lang=ur&q=fiqh&format=json" \
  -o notebook_fiqh.json
```

Steps:

1. Run one of the export commands above (or ask an MCP/OpenAPI assistant to call
   `export_notebook` / `/api/notebook/export`).
2. Open NotebookLM, create a notebook, and **Add source → Upload file**.
3. Upload the saved `.md` or `.json` file. For long works, export one book at a
   time to stay within NotebookLM source limits.

Filters: `lang` (`ur|ar|en|hi`), `book_id`, `q` (case-insensitive metadata match
on title/author/subject/book id), `limit` (1–200 books), `format`
(`markdown|json`).

---

## 4. Daily podcast RSS feeds

Every language has separate male and female feeds at `/feed/<lang>/<male|female>.xml`.
Episodes are generated per day by `generate_podcast.py` and served from
`/audio/daily/<lang>/<gender>/<date>.mp3`.

| Feed | URL |
| --- | --- |
| Urdu male | `__BASE_URL__/feed/ur/male.xml` |
| Urdu female | `__BASE_URL__/feed/ur/female.xml` |
| Arabic male/female | `__BASE_URL__/feed/ar/male.xml`, `__BASE_URL__/feed/ar/female.xml` |
| English male/female | `__BASE_URL__/feed/en/male.xml`, `__BASE_URL__/feed/en/female.xml` |
| Hindi male/female | `__BASE_URL__/feed/hi/male.xml`, `__BASE_URL__/feed/hi/female.xml` |

Subscribe by pasting a feed URL into any podcast app (Apple Podcasts, Pocket
Casts, AntennaPod, etc.), or inspect the latest episodes via
`GET /api/podcast/episodes?lang=ur&gender=male`.

Generate episodes:

```bash
python3 generate_podcast.py --all
python3 generate_podcast.py --lang ur --gender female --date 2026-12-21
```

---

## 5. Mobile PWA install

The web UI is installable as a Progressive Web App:

1. Open `__BASE_URL__/` in Chrome/Edge on Android or desktop, or Safari on iOS.
2. Android/Chrome: menu **⋮ → Add to Home screen / Install app** (or use the
   in-app **Install** button when shown).
3. iOS/Safari: **Share → Add to Home Screen**.
4. The service worker (`/sw.js`) caches the app shell and serves `/offline.html`
   when offline; `/manifest.webmanifest` supplies the icon, name, and theme color.

PWA assets are served at `/manifest.webmanifest`, `/sw.js`, `/offline.html`, and
`/icons/*` alongside the existing `/static/*` assets.

---

## 6. Gendered voice rule

Voice selection is intentional and enforced on the server:

- Every language has one male and one female edge-tts voice:
  - `ur`: `ur-PK-AsadNeural` (male) / `ur-PK-UzmaNeural` (female)
  - `ar`: `ar-SA-HamedNeural` (male) / `ar-SA-ZariyahNeural` (female)
  - `en`: `en-US-GuyNeural` (male) / `en-US-AriaNeural` (female)
  - `hi`: `hi-IN-MadhurNeural` (male) / `hi-IN-SwaraNeural` (female)
- A saved profile cookie (`maktaba_gender=male|female`) always wins over a
  `gender` query parameter. If no cookie exists, a valid query parameter is used;
  otherwise the default is `male`.
- Change the profile from the UI profile selector or
  `POST /api/profile` with `{"gender":"female","language":"ur"}`.
- The same rule applies to `/api/daily`, `/api/tts`, `/api/podcast/episodes`, and
  the daily podcast generator (`--gender`).

This keeps a consistent reciter/listener voice per user and device across the web
app, audio cache, and podcast feeds.

---

## 7. Roadmap: additional useful tools

- **Reading plans** — curated daily/weekly khatm or topical plans with progress
  tracking and streaks, exposed as MCP tools and a PWA checklist.
- **Offline packages** — downloadable per-book EPUB/Markdown/JSON bundles plus a
  service-worker cached "download for offline reading" shelf.
- **RAG / Q&A** — retrieval-augmented answers grounded in library pages with
  citations (book, author, page) and highlighted source snippets.
- **Notifications & reminders** — Web Push / email for the daily reading and new
  podcast episodes, with language and voice-gender preferences.
- **Native wrappers** — Capacitor/React Native shells around the PWA for home
  screen widgets, background audio playback, and offline storage.
- **Personal notes & highlights** — per-book annotations exportable to NotebookLM
  and shareable across MCP clients.
- **Audio library & playlists** — browse cached `/api/tts` audio by book/page,
  queue chapters, and resume playback across devices.
- **Multilingual cross-search** — transliteration-aware search and translation
  helpers for Urdu/Arabic queries in English/Hindi interfaces.
