# Claude Desktop / Claude MCP setup

Al-Maktaba exposes the same tools over two transports:

- **Local stdio** — run `mcp/server.py` directly from Claude Desktop.
- **Remote streamable HTTP** — connect Claude to `__BASE_URL__/mcp` (for example a
  `https://<name>.trycloudflare.com/mcp` quick tunnel in front of the service).

No authentication is required (read-only catalog/library access).

## Option 1: Local stdio (Claude Desktop)

1. Make sure the catalog and library databases exist (default paths):
   - `/data/maktaba/catalog.sqlite`
   - `/data/maktaba/library.sqlite`
2. Open the Claude Desktop configuration file:
   - macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
   - Windows: `%APPDATA%\Claude\claude_desktop_config.json`
   - Linux: `~/.config/Claude/claude_desktop_config.json`
3. Merge the example from `claude_desktop_config.example.json`:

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

4. Restart Claude Desktop. The tools `search_books`, `get_book`, `get_stats`,
   `list_filters`, `list_authors`, `get_author`, `search_library`,
   `get_library_book`, `get_library_page`, `get_daily_reading`,
   `list_podcast_episodes`, and `export_notebook` should appear.

You can verify the stdio server manually from a terminal:

```bash
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05"}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  | /usr/bin/python3.12 /data/work/al-maktaba-catalog/mcp/server.py \
      --db /data/maktaba/catalog.sqlite \
      --library /data/maktaba/library.sqlite
```

## Option 2: Remote connector (streamable HTTP)

Use the public tunnel base URL in place of `__BASE_URL__` (the backend substitutes
it at runtime in `/.well-known/mcp.json` and `/openapi.json`):

1. Confirm discovery works:
   ```bash
   curl -s __BASE_URL__/.well-known/mcp.json | jq .
   ```
2. In Claude's connector settings choose **Add custom connector** and enter:
   - **URL:** `__BASE_URL__/mcp`
   - **Transport:** Streamable HTTP
   - **Authentication:** None
3. If your Claude client only accepts a remote MCP server URL, use
   `__BASE_URL__/mcp` directly; initialize negotiates protocol `2024-11-05`.

Verify from the command line with the bundled stdlib client:

```bash
python3 /data/work/al-maktaba-catalog/mcp/discover.py \
  --base-url __BASE_URL__ --list

python3 /data/work/al-maktaba-catalog/mcp/discover.py \
  --base-url __BASE_URL__ \
  --call get_daily_reading \
  --args '{"lang":"ur"}'
```

The client discovers `/.well-known/mcp.json`, posts `initialize`,
`notifications/initialized`, `tools/list`, and optionally `tools/call` to `/mcp`.

## Resources and tools

Resources exposed over MCP:

- `maktaba://catalog/stats` — catalog totals and metadata
- `maktaba://library/books?lang=ur&limit=50` — ingested library books
- `maktaba://podcast/daily?lang=ur&date=YYYY-MM-DD` — daily reading

Tool arguments are JSON objects; see `plugins/mcp.json` and the schemas returned
by `tools/list` for details. Library/audio tools return `isError: true` when the
library database or podcast module is unavailable instead of crashing the
connection.
