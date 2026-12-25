# Hermes-style gateway evaluation for Discord / Slack / Email

## Decision

Do **not** replace OMP with Hermes as a second autonomous agent layer. Keep OMP as the
single worker/agent and use channel adapters in front of it.

## Findings

- Hermes Agent is a full Python agent with built-in messaging adapters (Telegram,
  WhatsApp, Slack, Discord, Signal, etc.) and a systemd service installer. It is useful
  if you want one multi-channel gateway, but it introduces another agent runtime and
  its own memory/tool model.
- For this box, the safest architecture is:
  - **Telegram:** existing `omp-telegram` bridge (active).
  - **WhatsApp:** official WhatsApp Cloud API webhook adapter (prepared in
    `integrations/whatsapp_cloud.py`); never Baileys/unofficial clients.
  - **Claude:** oh-my-claude remote MCP over authenticated tunnel.
  - **Discord / Slack / Email:** if desired, a Hermes-style gateway is the only part
    to adopt; configure it to call an OMP MCP tool/worker rather than duplicating the
    knowledge base and tools. Require channel allowlists, signature verification, and
    a dedicated service user.
- Do not expose raw `omp --mode rpc` publicly.

## WhatsApp Cloud API adapter

Prepared files:
- `integrations/whatsapp_cloud.py` — localhost webhook with Meta `X-Hub-Signature-256`
  verification, allowlisted sender numbers, OMP headless execution, and Graph API send.
- `deploy/whatsapp-cloud.service` — systemd unit, disabled until configured.

Required Meta credentials (only from Meta developer portal, never a third-party bridge):
- `WHATSAPP_VERIFY_TOKEN` (choose a random string; enter same in Meta webhook settings)
- `WHATSAPP_APP_SECRET` (Meta App Settings → Basic → App Secret)
- `WHATSAPP_ACCESS_TOKEN` (Meta WhatsApp System User token)
- `WHATSAPP_PHONE_NUMBER_ID`
- `WHATSAPP_ALLOWED_NUMBERS` (comma-separated E.164 numbers, e.g. `15551234567`)

Webhook URL to register with Meta:
`https://<your-domain-or-tunnel>/webhook`

The adapter listens on `127.0.0.1:8099`; expose only through an authenticated HTTPS
tunnel (Cloudflare Access or dedicated cloudflared route) and keep Basic Auth off the
webhook path only if Meta signature verification is configured.

## Discord / Slack / Email option

If multi-channel is needed later, run Hermes as a channel gateway only, point its
outbound task handler at OMP via MCP, and keep OMP's `agentfs` memory as the single
source of truth. Until then, no second agent layer is installed.
