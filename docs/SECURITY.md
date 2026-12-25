# Security review and safe internet access

## Current exposure

- Catalog service listens on **0.0.0.0:8080**; the EC2 security group is the network boundary (previously restricted to the owner's VPN IP `3.22.203.125/32`).
- Meilisearch (7700), queue admin (8092) and queue monitor (8091) bind to **127.0.0.1 only** and are not internet-exposed.
- The website does **not** expose an on-demand queue-request endpoint; internal queue admin is loopback-only.
- The instance role cannot read or edit security groups (`ec2:DescribeSecurityGroups` and `AuthorizeSecurityGroupIngress` are denied).
- Secrets (OpenRouter key, Meili key, dotfiles, web auth) live outside git under `/data/maktaba/secrets/` or `~/.config/gh/`; dotfiles repo is private and redacts AWS/API patterns.

## Controls added for public/tunnel use

1. **Optional HTTP Basic Auth** (`/data/maktaba/secrets/web_auth.env`, loaded by the systemd unit):
   - `MAKTABA_AUTH_USER` / `MAKTABA_AUTH_PASSWORD`; uses constant-time `hmac.compare_digest`.
   - Only `/api/health` and `/robots.txt` remain unauthenticated for probes.
   - Browser/API clients must send `Authorization: Basic ...`.
2. **TLS tunnel**: `cloudflared` quick tunnel to `http://127.0.0.1:8080` provides HTTPS; the app's Basic Auth gate protects every route. Tailscale is installed for tailnet-only access (`tailscale up --ssh`; login required).
3. **Input limits**: chat message ≤2000 chars; JSON body ≤64 KiB for chat; download range ≤1000 pages; path traversal guards on `/static/`; `Content-Disposition` filenames sanitized.
4. **Search/index isolation**: Meilisearch and queue/admin APIs stay loopback-only.

## Recommended hardening before broad public exposure

- Prefer **Tailscale / Cloudflare Access** (identity-aware proxy + MFA) over a shared password.
- Put a reverse proxy (Caddy/nginx) in front for HTTPS, request-rate limits, and origin restrictions; remove `Access-Control-Allow-Origin: *` or restrict it to trusted origins.
- Add per-IP rate limiting for `/api/chat`, `/api/tts`, `/api/notebook/export`, `/api/download`, `/mcp`.
- Move `/api/notebook/export` and MCP tools behind auth roles; keep download sizes bounded.
- Rotate the Basic Auth password regularly; never commit `/data/maktaba/secrets/`.
- Restrict SG ingress to known IPs or disable 8080 once an authenticated tunnel is active.
- Enable fail2ban/journal monitoring for 401 bursts and monitor queue/disk periodically via the housekeeping timer.
- Keep `MAKTABA_AUTH_PASSWORD` empty only for local development/tests; with it set, all browser users must authenticate.
