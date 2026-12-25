#!/usr/bin/env python3
"""Official WhatsApp Cloud API webhook adapter for OMP.

Security: verify Meta webhook signatures, require an allowlist of sender phone
numbers, and keep the webhook bound to localhost behind HTTPS/cloudflared.
Never use this module with unofficial Baileys bridges.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = os.environ.get("WHATSAPP_HOST", "127.0.0.1")
PORT = int(os.environ.get("WHATSAPP_PORT", "8099"))
VERIFY_TOKEN = os.environ.get("WHATSAPP_VERIFY_TOKEN", "")
ACCESS_TOKEN = os.environ.get("WHATSAPP_ACCESS_TOKEN", "")
APP_SECRET = os.environ.get("WHATSAPP_APP_SECRET", "")
PHONE_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "")
ALLOWED = {x.strip() for x in os.environ.get("WHATSAPP_ALLOWED_NUMBERS", "").split(",") if x.strip()}
API_VERSION = os.environ.get("WHATSAPP_API_VERSION", "v20.0")
OMP_BIN = os.environ.get("OMP_BIN", "/home/ec2-user/.local/bin/omp")
WORKSPACE = os.environ.get("OMP_WHATSAPP_WORKSPACE", "/home/ec2-user/tool/omp-telegram/workspace/whatsapp")


def verify_signature(secret: str, body: bytes, header: str) -> bool:
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest("sha256=" + expected, header)


def extract_messages(payload: dict) -> list[dict]:
    out = []
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            value = change.get("value") or {}
            for msg in value.get("messages", []) or []:
                text = ((msg.get("text") or {}).get("body") or "").strip()
                sender = str(msg.get("from") or "")
                if text and sender:
                    out.append({"from": sender, "id": msg.get("id", ""), "text": text[:4000]})
    return out


def run_omp(text: str) -> str:
    Path(WORKSPACE).mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            [OMP_BIN, "-p", "--no-lsp", "--max-time", "120", "--cwd", WORKSPACE, text],
            capture_output=True, text=True, timeout=150,
            env={**os.environ, "HOME": "/home/ec2-user"},
        )
        reply = (proc.stdout or "").strip() or (proc.stderr or "").strip()
        return reply[-3800:] if reply else "(OMP returned no output)"
    except Exception as exc:
        return f"(OMP error: {type(exc).__name__}: {exc})"


def send_whatsapp(to: str, text: str) -> None:
    if not ACCESS_TOKEN or not PHONE_ID:
        raise RuntimeError("WhatsApp Cloud credentials are not configured")
    url = f"https://graph.facebook.com/{API_VERSION}/{PHONE_ID}/messages"
    for start in range(0, len(text), 4000):
        chunk = text[start:start + 4000]
        body = json.dumps({
            "messaging_product": "whatsapp",
            "to": to,
            "type": "text",
            "text": {"body": chunk, "preview_url": False},
        }).encode()
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Authorization": f"Bearer {ACCESS_TOKEN}",
            "Content-Type": "application/json",
        })
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()


def handle_message(msg: dict) -> None:
    sender = msg["from"]
    if sender not in ALLOWED:
        return
    reply = run_omp(msg["text"])
    send_whatsapp(sender, reply)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), fmt % args, flush=True)

    def _send(self, code: int, body: bytes = b"", content_type: str = "text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(parsed.query)
        if parsed.path != "/webhook":
            self._send(404)
            return
        mode = (q.get("hub.mode") or [""])[0]
        token = (q.get("hub.verify_token") or [""])[0]
        challenge = (q.get("hub.challenge") or [""])[0]
        if mode == "subscribe" and VERIFY_TOKEN and hmac.compare_digest(token, VERIFY_TOKEN):
            self._send(200, challenge.encode())
        else:
            self._send(403)

    def do_POST(self):  # noqa: N802
        if urllib.parse.urlsplit(self.path).path != "/webhook":
            self._send(404)
            return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send(400)
            return
        if length > 2 * 1024 * 1024:
            self._send(413)
            return
        body = self.rfile.read(length)
        sig = self.headers.get("X-Hub-Signature-256", "")
        if APP_SECRET and not verify_signature(APP_SECRET, body, sig):
            self._send(403)
            return
        self._send(200)
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception:
            return
        for msg in extract_messages(payload):
            threading.Thread(target=handle_message, args=(msg,), daemon=True).start()


def main() -> None:
    if not VERIFY_TOKEN or not APP_SECRET:
        print("WHATSAPP_VERIFY_TOKEN and WHATSAPP_APP_SECRET are required", flush=True)
        raise SystemExit(2)
    print(f"WhatsApp webhook listening on {HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
