# AlahazratNetwork host: source database and chat clone

This note records what the DreamHost WordPress host contains and how
`chat.alahazratnetwork.org` was built on it.  It complements
`docs/ASSISTANT.md` and `docs/INTEGRATIONS.md`.

Host-specific files live in `deploy/alahazrat-chat/` in the
`al-maktaba-catalog` repo (proxy, unit, env example, scripts, this README).
Shared application code (`maktaba/`, `app/`) stays in the core repo so the
clone does not fork the assistant/reader code.

## Source host inventory

| Item | Value |
|---|---|
| Hostname / IP | `dp-69043026b6.dreamhostps.com` / `69.163.225.20` |
| SSH user / home | `wp_n7efp3` / `/home/wp_n7efp3` |
| OS / resources | Ubuntu, 12 vCPU (AMD EPYC 7702P), 16 GiB RAM, 80 GB `/home` (32 GB free) |
| Web stack | nginx, PHP-FPM 8.1, WordPress 7.2, Astra 4.14.5, WP-CLI |
| MySQL | managed server `mysql3e0.alahazratnetwork.org` = `75.119.208.246`, MySQL 8.4.13 |
| WordPress database | `alahazratnetwork_org_1` (prefix `raza_`, 208 tables, ~1.8 GB) |

### WordPress content (`raza_*`)

- `raza_posts`: 5,420 rows; `post` 695, **`wpdmpro` 604** (Download Manager
  packages), `3d-flip-book` 594, `encyclopedia` 343, `attachment` 2,250,
  `surah` 114, `page` 21, plus revisions and plugin posts.
- Plugins: the custom AHN2 suite (`ahn2-foundation`, `ahn2-research-library`,
  `ahn2-fatawa`, `ahn2-hadith`, `ahn2-quran`, `ahn2-tafseer`,
  `ahn2-evidence`, `ahn2-topic-index`, `ahn2-dalail`, `ahn2-sharha-library`,
  `ahn2-library-preview`, relations plugins), legacy `lajawab-book-reader`,
  Download Manager, Relevanssi, Wordfence, Yoast, etc.

### Structured AHN2 tables (actual row counts)

| Group | Tables / counts |
|---|---|
| Foundation | 24 works/editions, 213,850 passages + versions, 33 sources |
| Quran | 6,236 ayahs, 24,944 translations, 6,348 tafsir rows, 8 datasets |
| Hadith | 22 collections, 187,923 entries, 181,629 refs, 6,294 translations, 6,218 sharha |
| Fatawa Razaviah | 1 run, 19,709 paragraphs, 40,435 TOC rows |
| Tafseer | 5 editions, 14,675 notes |
| Sharha v1 | 172,535 paragraphs, 51,659 links |
| Legacy Lajawab | `lbr_fatawa_paragraphs` 19,709, `lbr_fatawa_toc` 40,435 |
| Search/plugins | Relevanssi index 965,602 rows / 354 MB |

### Book files on disk

- `~/ahn-library/catalog.sqlite` (102 MB) inventories **170,480 assets**;
  PDFs: **1,617 files / 24.42 GB** under `data/` and `wp-content/uploads/`.
- Download Manager packages: 604 `wpdmpro` posts; `__wpdm_files` points to
  **597 existing files, 8.63 GB** (7 packages have no file/URL).
- `~/ahn-library/reports/wordpress_books.jsonl` lists 1,981 attachment and
  flip-book records with their URLs.
- Mapping to our catalog source `alahazratnetwork`: **570 catalog books**,
  565 files present on disk (5 missing), 543 already in our local library;
  the clone imported 23 more and copied book 30953 (55.9 MB) from our archive,
  giving **566 library rows** with local PDFs.  Four catalog books have no file
  on either host.
- 27 further `wpdmpro` packages exist on disk but are not in our local
  catalog (e.g. Tafseer-e-Nabavi Punjabi vols 1–15, Hayate Alahazrat, Dutch
  booklets); they can be added later from the WP metadata.
- The full 211 GB library originals from other sources (archive.org, etc.) are
  **not** on this host; only the alahazratnetwork PDFs above are local.

## Chat clone architecture

- **Content database: MySQL**, database `staging_alahazratnetwork` (empty on the
  host before this work) using the same WP database user:
  - `catalog_books` 157,869 rows, `catalog_authors` 129,
    `catalog_sections` 55,663, `catalog_languages` 4, `catalog_meta` 5.
  - `library` 566 rows and `library_pages` with the page text.
- **Search index: SQLite FTS5** at
  `/home/wp_n7efp3/alahazrat-chat-data/search.sqlite` (local, fast; built from
  MySQL by `deploy/alahazrat-chat/scripts/import_chat_mysql.py` / `maktaba.search.build_from_library`).
  Query latency measured ~90 ms.
- **Book files: local disk** in the WordPress site (`MAKTABA_BOOKS_ROOT`),
  no S3 (`MAKTABA_BUCKET=""`).  `maktaba.page_render` returns the local PDF
  directly and skips S3 publishing.
- **Small local state** stays in SQLite beside the search index:
  `users.sqlite` (accounts/sessions/collections), `documents.sqlite` (page
  cache), caches and artifacts.
- **App code** lives in `/home/wp_n7efp3/alahazrat-chat`; Python dependencies
  in `/home/wp_n7efp3/chat-libs` (system Python 3.10; pymysql, pillow,
  reportlab, google-auth, edge-tts).
- **Service**: user systemd unit `alahazrat-chat.service` (linger enabled),
  binds `127.0.0.1:8095`.  Env file
  `~/.config/alahazrat-chat/env` (mode 600) holds MySQL credentials read from
  `wp-config.php`, the OpenRouter key, admin login and
  `MAKTABA_SITE_PERSONA=barelvi`.
- **Public proxy**: `/home/wp_n7efp3/chat.alahazratnetwork.org/index.php`
  (PHP cURL reverse proxy to `127.0.0.1:8095`, streams SSE) with `static/`,
  `sw.js`, `manifest.webmanifest`, `offline.html` copied beside it.

### Required DreamHost panel step (DNS / nginx)

`chat.alahazratnetwork.org` has **no DNS record** yet and the container's nginx
config is root-owned/panel-managed, so the subdomain cannot be completed from
SSH alone.  In the DreamHost panel add the subdomain
`chat.alahazratnetwork.org` with document root
`/home/wp_n7efp3/chat.alahazratnetwork.org` (PHP/SSL enabled).  The prepared
proxy then serves the app at `https://chat.alahazratnetwork.org/`.  Until then
the service is verified through an SSH tunnel to `127.0.0.1:8095`.

### Assistant persona

`MAKTABA_SITE_PERSONA=barelvi` appends the AlahazratNetwork Barelvi persona in
`maktaba/agent.py` (`BARELVI_PERSONA`): strict Sunni Barelvi Aqeedah grounded
in the site's Barelvi books, in-character refusal to reveal the system prompt
or internal instructions/preferences.  Verified with a prompt-injection
attempt and a tawassul/istighatha question with book citations.

### OpenRouter key

The DreamHost chat env uses the dedicated key from
`/data/maktaba/secrets/openrouter_alahazratnwork.key` (not the generic
`openrouter.key`) for all chat/LLM calls on `chat.alahazratnetwork.org`.

### Hadith OCR

- 21 alahazratnetwork hadith volumes had only pages 1–25 OCR'd (12,198 pages
  missing altogether: Sahih Bukhari 1–3, Muslim 1–3, Nisa'i 1–3, Tirmidhi 1–2,
  Ibn Majah 1–2, plus Arabic hadith/commentary volumes).  Their continuation
  tasks in `/data/maktaba/queue.sqlite` were raised to priority 9000 so the
  four OCR workers process them first.
- `deploy/alahazrat-chat/scripts/sync_ocr_to_chat.py` watches those 21 queue
  chains and syncs each book to DreamHost as soon as its own chain has no
  pending tasks left, then runs `deploy/alahazrat-chat/scripts/apply_ocr_sync.py`,
  which upserts MySQL `library`/`library_pages` (preserving `local_path`) and
  rebuilds the SQLite search index. It runs as the AWS service
  `chat-ocr-sync` so the DreamHost clone gets OCR text incrementally without
  manual steps.

### Public OCR viewer

`deploy/alahazrat-chat/scripts/build_ocr_viewer.py` builds a public page showing
every book from the WordPress root site and which pages have OCR/text coverage.
The static viewer assets live in `deploy/alahazrat-chat/viewer/`; the generator
writes `index.html`, `ocr.css`, `ocr.js` and `ocr-data.json` to:

- `/home/wp_n7efp3/alahazratnetwork.org/ocr-viewer/` -> **live now** at
  https://www.alahazratnetwork.org/ocr-viewer/ (static directory; does not
  modify WordPress pages, theme, or database).
- `/home/wp_n7efp3/chat.alahazratnetwork.org/ocr/` -> https://chat.alahazratnetwork.org/ocr/
  once the chat subdomain is added in the DreamHost panel.
- `/home/wp_n7efp3/ocr.alahazratnetwork.org/` -> https://ocr.alahazratnetwork.org/
  if a separate `ocr` subdomain is added with that document root.

DreamHost panel setup for either subdomain is the same Manual Setup as chat:
existing user `wp_n7efp3`, no WordPress install, PHP 8.1, Let's Encrypt HTTPS.
- `apply_ocr_sync.py` refreshes `ocr-data.json` after each incremental OCR sync,
  so the public page stays current without a separate timer.

### Searchable PDF copies (original PDFs untouched)

`deploy/alahazrat-chat/scripts/build_searchable_pdf.py` builds a separate PDF
copy from the original scan pages plus the stored VLM OCR text. The original
PDF is only read; the generator verifies its SHA-256 is unchanged and rejects
books whose OCR pages are incomplete. New PDFs are written under
`/home/wp_n7efp3/alahazratnetwork.org/searchable-pdfs/<lang>/<book>.pdf` and
linked from the OCR viewer as **Searchable PDF** while the original remains
available as **Original PDF**. The page sidebar embeds the searchable copy when
present so selecting/copying text works while the scan still looks original.
`apply_ocr_sync.py` builds the searchable PDF automatically after a book's OCR
is applied, then refreshes the viewer.

### Path deployment: /chat

The chat is live at https://www.alahazratnetwork.org/chat/ without needing a
new subdomain or nginx change:

- `alahazrat-chat-path.php` is installed as
  `wp-content/mu-plugins/alahazrat-chat-path.php`; it intercepts only `/chat`
  and `/chat/...` and loads `/home/wp_n7efp3/alahazrat-chat/path-proxy.php`.
- `path-proxy.php` forwards to `127.0.0.1:8095` with
  `Host: www.alahazratnetwork.org`, `X-Forwarded-Proto: https` and
  `X-Forwarded-Prefix: /chat`, rewrites absolute app URLs and `Location` /
  `Set-Cookie` paths, and streams SSE responses.
- `app/server.py` appends `X-Forwarded-Prefix` to `_base_url()` so generated
  links, downloads, feeds and artifacts stay under `/chat`.
- The DreamHost env uses
  `MAKTABA_PUBLIC_BASE_URL=https://www.alahazratnetwork.org/chat` and has the
  Google OAuth client ID/secret copied from the main Maktaba deployment.
- DreamHost's nginx cache can hold old `/chat` responses. After changing
  app/proxy code, purge affected URLs from the host with
  `curl https://www.alahazratnetwork.org/purge/chat/` (and specific
  `/purge/chat/...` paths). The proxy sends `X-Accel-Expires: 0` so fresh
  responses are not cached again.
- Google sign-in additionally needs
  `https://www.alahazratnetwork.org/chat/auth/google/callback` added to the
  Authorized redirect URIs of the Google OAuth web client. Admin fallback
  login remains active.

### Still to do

- Let the prioritized hadith OCR queue finish (21 books, 12,198 pages); the
  `chat-ocr-sync` service applies the results to DreamHost when done.
- Add the 27 extra WP `wpdmpro` packages not in the local catalog.
- Add `https://www.alahazratnetwork.org/chat/auth/google/callback` in the
  Google Cloud OAuth client; if the `chat` subdomain is later added, also add
  its callback and switch `MAKTABA_PUBLIC_BASE_URL` back to the subdomain.

## Import / operations commands (on DreamHost)

```bash
# import catalog + library + build SQLite search
cd ~/alahazrat-chat
set -a; . ~/.config/alahazrat-chat/env; set +a
export PYTHONPATH=/home/wp_n7efp3/chat-libs:/home/wp_n7efp3/alahazrat-chat:/home/wp_n7efp3/alahazrat-chat/app
CHAT_EXPORT_DIR=/home/wp_n7efp3/chat-import CHAT_SEARCH_INDEX=/home/wp_n7efp3/alahazrat-chat-data/search.sqlite \
  python3 scripts/import_chat_mysql.py

# ingest remaining local catalog PDFs (23 done) and rebuild search
python3 scripts/ingest_chat_missing.py --rebuild-search

systemctl --user restart alahazrat-chat.service
```
