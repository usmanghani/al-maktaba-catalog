# External chat, triggers, and automation

## Systemd services vs cron

All schedules in this repo use **systemd timers** (`*.timer` + `*.service`), not cron:

- `maktaba-watchdog.timer` — restarts failed core catalog/ingest services every minute
- `maktaba-index-refresh.timer` — daily upstream catalog maintenance (Rekhta capped via `SKIP_REKHTA=1`)
- `maktaba-podcast.timer` — daily audiobook episode generation
- `sync-dotfiles.timer` — scheduled dotfiles snapshot/redaction sync
- `omp-housekeeping.timer` — 4×/day OMP status report, work request, and headless triage

Inspect with `systemctl list-timers --all`; change schedules by editing `deploy/*.timer` and reinstalling.

## Agent-friendly website chat

- UI: **Ask the Library** button (top-right) opens the guide drawer with quick prompts.
- API: `POST /api/chat` with `{message, lang, history?}` returns `{reply, actions, books, quick_replies}`.
- Actions: open reader at a page, book details, catalog search, text download (`GET /api/download?...`), daily audiobook, guided subject tours.
- Limits: message ≤ 2000 chars; JSON body ≤ 64 KiB; downloads capped at 1000 pages.

## Authenticated access

- App-level Basic Auth via `/data/maktaba/secrets/web_auth.env` (`MAKTABA_AUTH_USER`, `MAKTABA_AUTH_PASSWORD`); `/api/health` and `/robots.txt` remain probeable.
- HTTPS tunnel: `cloudflared-whatsapp.service` (`/home/ec2-user/.cloudflared/config.yml`) routes `catalog.maktaba.stream` and `whatomp.maktaba.stream` to the app on `127.0.0.1:8080`; `cloudflared-catalog.service` has a separate tunnel config for the same hostname. Sign-in is handled by the app (Google OIDC / dev login), not Basic Auth.
- Tailscale is installed; `tailscale up --ssh` requires the owner to authenticate. Recommended long-term: Tailscale Funnel/Cloudflare Access (identity-aware).

## Claude / oh-my-claude

- Plugin installed: `omp plugin install github:avianthonf/oh-my-claude` (`~/.local/bin/oh-my-claude`).
- Remaining setup requires owner Tailscale login + sidecar/release pairing:
  1. `~/.local/bin/oh-my-claude setup --yes` (or without `--yes`)
  2. Open the printed Tailscale login URL and approve the node; enable HTTPS/Funnel in Tailscale admin if prompted.
  3. `~/.local/bin/oh-my-claude remote pair`
  4. Add the connector URL in claude.ai → Settings → Connectors → Add custom connector (Streamable HTTP, OAuth client: Register automatically) and enter the pairing code.
  5. Keep at least one omp window open while Claude uses the connector.
- Claude Code local: `claude mcp add oh-my-claude -- oh-my-claude mcp`.

## Telegram bridge

- Binary downloaded and installed: `/home/ec2-user/tool/omp-telegram/omp-telegram` (v0.18.1).
- Systemd unit prepared: `omp-telegram.service` (disabled until configured).
- Required owner inputs:
  - Create a bot with `@BotFather` and copy its token.
  - Get numeric user ID/chat ID; copy `/home/ec2-user/.config/omp-telegram.env.template` to `~/.config/omp-telegram.env`, fill values, `chmod 600`.
  - `sudo systemctl enable --now omp-telegram.service`
- Only one polling bridge may use a bot token at a time.

## External trigger options

- **Telegram** (bridge above) — polling, no inbound port required; allowlist users/chats.
- **Claude** (oh-my-claude via Tailscale Funnel/remote MCP) — identity-aware OAuth.
- **Claude Code / MCP** — local stdio server `oh-my-claude mcp`, or remote MCP with OAuth/token.
- **OpenAI-compatible** — expose MCP/HTTP tool via an authenticated gateway; do not expose raw `omp --mode rpc`.
- **WhatsApp** — official Cloud API adapter is the safe path; Baileys/Hermes/OpenClaw are third-party and have ban/security risk.
- **HTTP webhooks** — systemd socket-activated service/API with shared-secret/HMAC and rate limits, or GitHub Actions scheduled dispatch for builds.
- **Email/SMS/Discord/Slack** — Hermes-style gateway if multi-channel is needed; it adds another agent layer, so keep omp as the tool/worker behind MCP.

## Agent browser & desktop

- Browser automation is available through the built-in omp Chromium browser tooling (headless).
- Installed virtual desktop packages: `Xvfb` (`/usr/bin/Xvfb`) and TigerVNC (`/usr/bin/vncserver`); run a private display with `Xvfb :99`/`vncserver`, never expose VNC publicly.
- `tailscale` and `cloudflared` are installed; `cloudflared-whatsapp.service` provides the HTTPS tunnels (`catalog.maktaba.stream`, `whatomp.maktaba.stream`).
