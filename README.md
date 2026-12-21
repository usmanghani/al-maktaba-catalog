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
S3 under language/category prefixes, indexes them in SQLite FTS5 (`library.sqlite`), and the web
app exposes a responsive in-browser **reader + inside-book/global full-text search**.
Current pilot library: **15 ingested books** across `ur` (3), `ar` (6), `en` (4), `hi` (2).
The 110k-record catalog is not bulk-downloaded yet; the ingester is resumable and batchable.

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

Requires **Python 3.9+** (standard library only; FTS5 enabled in SQLite) + `aws` CLI and
`poppler-utils` (`pdftotext`) for ingestion. No pip installs.

## Layout

| Path | Purpose |
|---|---|
| `build_catalog.py` | Downloads/reads upstream `meta.json`, `books-<lang>.json`, `sections-<lang>.json`, `authors.csv`; builds SQLite DB + FTS5 index atomically |
| `maktaba/catalog.py` | Read-only query layer: search, filters, pagination, book detail/copies + author profiles, stats, authors |
| `maktaba/library.py` | Read-only reader layer over `library.sqlite`: ingested books, paged text, in-book search, cross-book FTS5 search |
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
manifest/objects). Tables: `library` (metadata + S3 keys + sha256 + page/text stats),
`library_pages` (page text), `library_fts` (FTS5 over title/author/body with
`unicode61 remove_diacritics 2`).

Text extraction rules:
- direct PDFs: `pdftotext -enc UTF-8`; `kitabosunnat` RTL font streams are reversed back to
  logical order; bidi control characters stripped.
- archive.org single-PDF items: original PDF + `_djvu.txt` sidecar, preferring OCR text when
  the PDF text layer is missing or fails script-quality checks (e.g. legacy Hindi fonts).
- quality gates skip watermark-only/repetitive PDFs, sparse text layers (<180 chars/page), and
  non-Devanagari Hindi gibberish; skipped records are not uploaded.
- pilot currently prefers proven text sources: `dawateislami` (Arabic), `alahazratnetwork`
  (English), archive.org OCR (Urdu/Hindi); image-only Urdu/Hindi scans require OCR before they
  become readable text; a future OCR worker can archive originals without requiring a text layer.
- resumable: existing `(lang, book_id)` rows are skipped; `--replace` re-ingests.
- full-catalog sweep is intentionally not run unattended (110k records, many large/multi-file
  archive items, restricted sources like Rekhta/Telegram/Scribd); run bounded batches with
  `--limit` / `--langs` / `--sources` / `--book-ids` as storage/time allow.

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
| `GET /api/library/search?q=&lang=&limit=` | `q`, `lang`, `limit` | Cross-book full-text search over extracted content (FTS5 snippets with `⟦...⟧` highlight markers) |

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

## Tests

```sh
python3 -m unittest discover -s tests -v
```

Tests build small fixture catalog + library databases (including Urdu/Arabic search, dedupe,
optional fields, filters, pagination, validation, curated authors/variants, source URLs, paged
reader/in-book search/full-text search) and exercise the query layers, HTTP API over a real
socket, and the MCP server over stdio.

## Data source & attribution

Catalog data: **Al-Maktaba al-Basiqa** by Abu Ameer Khusraw —
<https://github.com/abuameerkhusraw/al-maktaba-al-basiqa> and
<https://abuameerkhusraw.github.io/al-maktaba-al-basiqa/>.
Author profiles derive from upstream `data/authors.csv`. The upstream project does not declare
a license; this repo contains code, an index of links/metadata, and an ingestion pipeline.
Downloaded originals/extracted text live in S3 (private bucket); rights to books remain with
their authors/publishers. Full-catalog bulk download/redistribution should respect source terms
and applicable copyright.
