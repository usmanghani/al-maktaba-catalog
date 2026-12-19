# al-maktaba-catalog

A normalized, searchable **catalog** and **application** built around
[Al-Maktaba al-Basiqa](https://github.com/abuameerkhusraw/al-maktaba-al-basiqa)
by Abu Ameer Khusraw ([website](https://abuameerkhusraw.github.io/al-maktaba-al-basiqa/)).

The catalog indexes the upstream JSON files (updated daily by upstream's harvest) into a
local SQLite + FTS5 database and exposes it through:

- a **web UI + JSON API** (`app/server.py`, stdlib HTTP server)
- an **MCP (Model Context Protocol) stdio connector** (`mcp/server.py`) for agents

No book files are stored or redistributed; every record links to its original source page
(archive.org, Telegram, publisher/library sites, etc.).

## Quick start

```sh
# 1) Build the catalog (downloads upstream JSON once into .cache/site-data)
python3 build_catalog.py --out catalog.sqlite

# or reuse an existing site/data directory (no re-download, add --refresh to re-fetch)
python3 build_catalog.py --data-dir /path/to/al-maktaba-al-basiqa/site/data --out catalog.sqlite

# 2) Run the web UI + API
python3 app/server.py --db catalog.sqlite --host 127.0.0.1 --port 8080

# 3) Run the MCP connector (stdio) for an agent client
python3 mcp/server.py --db catalog.sqlite
```

Requires **Python 3.9+** (standard library only; FTS5 enabled in SQLite). No pip installs.

## Layout

| Path | Purpose |
|---|---|
| `build_catalog.py` | Downloads/reads upstream `meta.json`, `books-<lang>.json`, `sections-<lang>.json`; builds SQLite DB + FTS5 index atomically |
| `maktaba/catalog.py` | Read-only query layer: search, filters, pagination, book detail/copies, stats, authors |
| `app/server.py` | HTTP API + static UI server (`ThreadingHTTPServer`) |
| `app/static/` | Vanilla JS/CSS/HTML UI (RTL aware for Urdu/Arabic, dark mode via `prefers-color-scheme`) |
| `mcp/server.py` | MCP stdio JSON-RPC server exposing catalog tools to agents |
| `tests/test_catalog.py` | Regression tests for builder, queries, HTTP API, MCP protocol |

## Catalog database

Built from upstream record arrays:
`[id, title, author, fann, maslak, century, work_key, downloads, year, source, alt_title, source_label, ...]`

- Deduplicated per language by record `id` (keeps the row with more downloads).
- Optional tail fields are normalized: Telegram adds `channel_title`, `size`; site sources add
  `page`, `pdf`, `cover`, `reader`.
- Tables: `books` (one row per record), `sections` (darsiyat / makhtutat / taaruf),
  `languages` (upstream per-language metadata), `meta` (built_at, upstream updated, attribution),
  `books_fts` (FTS5 over title, author, alt_title, source_label, book_id with
  `unicode61 remove_diacritics 2` for Arabic/Urdu search).
- Indexes on `(lang, downloads/fann/maslak/century/source/work_key/author)`.

Current upstream size (2026-12-19): ~110k records across `ur` (54,670), `ar` (41,262),
`en` (12,531), `hi` (1,595); the catalog DB is ~40 MB, build takes a few seconds.

## HTTP API

| Endpoint | Parameters | Notes |
|---|---|---|
| `GET /api/health` | — | status, book count, catalog update date |
| `GET /api/stats` | — | upstream metadata + language counts |
| `GET /api/languages` | — | ordered language list with labels/counts |
| `GET /api/filters?lang=ur` | `lang` | available fann / maslak / century / source / section values with counts |
| `GET /api/books` | `lang` (default `ur`), `q`, `fann`, `maslak`, `century` (int or `none`), `source`, `section`, `author`, `sort` (`relevance`, `downloads`, `title`, `newest`, `oldest`, `century`), `limit` (1–200, default 30), `offset` | Returns `{total, limit, offset, sort, books:[...]}`; `q` uses FTS5 prefix search over title/author/alt_title/source_label/id |
| `GET /api/book?lang=ur&id=<book_id>` | `lang`, `id` | One record plus `copies` (same `work_key`) and `url` |
| `GET /api/authors?lang=ur&q=&limit=` | `lang`, `q`, `limit` (1–500) | Authors with record counts |

Each book includes `uid`, `lang`, `book_id`, `title`, `author`, `fann`, `maslak`, `century`,
`work_key`, `downloads`, `year`, `source`, `alt_title`, `source_label`, `channel_title`, `size`,
`page`, `pdf`, `cover`, `reader`, computed `url`.

Example:

```sh
curl "http://127.0.0.1:8080/api/books?lang=ur&q=%D9%86%D9%85%D8%A7%D8%B2&fann=fiqh&limit=5"
```

## MCP tools

The MCP server speaks newline-delimited JSON-RPC 2.0 on stdio and implements
`initialize`, `tools/list`, `tools/call` (plus `ping`/`shutdown`):

- `search_books` — same filters as `/api/books` (`q`, `lang`, `fann`, `maslak`, `century`, `source`, `section`, `author`, `sort`, `limit`, `offset`)
- `get_book` — `{lang, book_id}` → record + copies
- `get_stats` — catalog metadata/summary
- `list_filters` — `{lang}` → filter values with counts
- `list_authors` — `{lang, q, limit}` → authors with counts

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

Tests build a small fixture catalog (including Urdu/Arabic search, dedupe, optional fields,
filters, pagination, validation) and exercise the query layer, HTTP API over a real socket,
and the MCP server over stdio.

## Data source & attribution

Catalog data: **Al-Maktaba al-Basiqa** by Abu Ameer Khusraw —
<https://github.com/abuameerkhusraw/al-maktaba-al-basiqa> and
<https://abuameerkhusraw.github.io/al-maktaba-al-basiqa/>.
The upstream project does not declare a license; this repo contains code and an index of
links/metadata only, not book files. Rights to books remain with their authors/publishers.
