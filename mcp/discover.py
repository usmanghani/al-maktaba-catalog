#!/usr/bin/env python3
"""Browse and call the Al-Maktaba MCP server over HTTP(S).

Examples:
  # Discover the endpoint from /.well-known/mcp.json and list tools
  python3 mcp/discover.py --base-url http://127.0.0.1:8080 --list

  # Talk directly to the streamable HTTP endpoint
  python3 mcp/discover.py --url http://127.0.0.1:8080/mcp --list

  # Call a tool with JSON arguments
  python3 mcp/discover.py --base-url http://127.0.0.1:8080 \
      --call get_library_page --args '{"lang": "ur", "book_id": "abc", "page": 1}'

The CLI performs the standard JSON-RPC handshake:
initialize -> notifications/initialized -> tools/list -> (tools/call).
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from maktaba import __version__ as MAKTABA_VERSION  # noqa: E402
except Exception:  # pragma: no cover
    MAKTABA_VERSION = "0.1.0"

DEFAULT_PROTOCOL = "2024-11-05"
USER_AGENT = f"al-maktaba-discover/{MAKTABA_VERSION}"


class DiscoveryError(RuntimeError):
    """Raised when discovery or an MCP HTTP round trip fails."""


def normalize_base_url(base_url: str) -> str:
    base = (base_url or "").strip()
    if not base:
        raise ValueError("base URL is empty")
    if "://" not in base:
        base = "http://" + base
    return base.rstrip("/")


def _parse_sse(text: str) -> Any:
    events = []
    data_lines = []
    for line in text.splitlines():
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif not line.strip():
            if data_lines:
                events.append("\n".join(data_lines))
                data_lines = []
    if data_lines:
        events.append("\n".join(data_lines))
    parsed = []
    for event in events:
        if event.strip() == "[DONE]":
            continue
        try:
            parsed.append(json.loads(event))
        except json.JSONDecodeError:
            continue
    for item in reversed(parsed):
        if isinstance(item, dict) and ("result" in item or "error" in item):
            return item
    return parsed[-1] if parsed else None


def _parse_body(raw: bytes, headers: Dict[str, str]) -> Any:
    if not raw or not raw.strip():
        return None
    text = raw.decode("utf-8", "replace")
    content_type = (headers.get("content-type") or "").lower()
    stripped = text.lstrip()
    if "text/event-stream" in content_type or stripped.startswith("event:") or stripped.startswith("data:"):
        return _parse_sse(text)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise DiscoveryError(f"invalid JSON response: {exc}") from exc


def http_json(
    url: str,
    payload: Any = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 20.0,
) -> Tuple[int, Any, Dict[str, str]]:
    """Perform a GET (payload is None) or POST JSON request with stdlib urllib."""
    request_headers = {
        "Accept": "application/json, text/event-stream",
        "User-Agent": USER_AGENT,
    }
    if headers:
        request_headers.update(headers)
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
        method = "POST"
    req = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            status = int(getattr(resp, "status", 200) or 200)
            resp_headers = {str(k).lower(): str(v) for k, v in (resp.headers.items() if resp.headers else [])}
    except urllib.error.HTTPError as exc:
        try:
            raw_err = exc.read()
        except Exception:
            raw_err = b""
        detail = raw_err.decode("utf-8", "replace")[:500]
        raise DiscoveryError(f"HTTP {exc.code} for {url}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise DiscoveryError(f"request failed for {url}: {exc.reason}") from exc
    return status, _parse_body(raw, resp_headers), resp_headers


def discover_manifest(base_url: str, timeout: float = 20.0) -> Tuple[Dict[str, Any], str]:
    """Fetch /.well-known/mcp.json and resolve the MCP endpoint URL."""
    base = normalize_base_url(base_url)
    manifest_url = f"{base}/.well-known/mcp.json"
    _, data, _ = http_json(manifest_url, None, timeout=timeout)
    if not isinstance(data, dict):
        raise DiscoveryError(f"invalid MCP manifest at {manifest_url}")
    candidate = data.get("endpoint") or data.get("mcp_endpoint") or data.get("url") or "/mcp"
    candidate = str(candidate).replace("__BASE_URL__", base)
    if candidate.startswith("/"):
        endpoint = base + candidate
    elif "://" not in candidate:
        endpoint = base + "/" + candidate
    else:
        endpoint = candidate
    return data, endpoint.rstrip("/")


def parse_args_json(raw: Optional[str]) -> Dict[str, Any]:
    if raw is None or not str(raw).strip():
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"--args must be valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("--args must be a JSON object")
    return value


class McpHttpClient:
    """Minimal streamable-HTTP JSON-RPC 2.0 client."""

    def __init__(self, endpoint: str, timeout: float = 20.0, protocol: str = DEFAULT_PROTOCOL):
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout
        self.protocol = protocol
        self.session_id: Optional[str] = None
        self._next_id = 0

    def _rpc_headers(self) -> Dict[str, str]:
        headers: Dict[str, str] = {}
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def request(self, method: str, params: Optional[Dict[str, Any]] = None, *, notification: bool = False) -> Any:
        payload: Dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not notification:
            self._next_id += 1
            payload["id"] = self._next_id
        if params is not None:
            payload["params"] = params
        _, data, headers = http_json(
            self.endpoint, payload, headers=self._rpc_headers(), timeout=self.timeout
        )
        session_id = headers.get("mcp-session-id")
        if session_id:
            self.session_id = session_id
        if notification:
            return data if data is not None else {"status": "accepted"}
        if not isinstance(data, dict):
            raise DiscoveryError(f"expected JSON-RPC response for {method}")
        return data

    def initialize(self) -> Dict[str, Any]:
        response = self.request(
            "initialize",
            {
                "protocolVersion": self.protocol,
                "capabilities": {},
                "clientInfo": {"name": "al-maktaba-discover", "version": MAKTABA_VERSION},
            },
        )
        self.request("notifications/initialized", notification=True)
        return response

    def list_tools(self) -> Dict[str, Any]:
        return self.request("tools/list", {})

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.request("tools/call", {"name": name, "arguments": arguments or {}})


def run_discover(
    *,
    base_url: Optional[str] = None,
    url: Optional[str] = None,
    list_tools: bool = False,
    call_tool: Optional[str] = None,
    arguments: Optional[Dict[str, Any]] = None,
    timeout: float = 20.0,
    protocol: str = DEFAULT_PROTOCOL,
) -> Dict[str, Any]:
    """Discover the endpoint, initialize, list tools, and optionally call one tool."""
    manifest: Optional[Dict[str, Any]] = None
    if url:
        endpoint = url.rstrip("/")
    elif base_url:
        manifest, endpoint = discover_manifest(base_url, timeout=timeout)
    else:
        raise ValueError("either base_url or url is required")

    client = McpHttpClient(endpoint, timeout=timeout, protocol=protocol)
    init_response = client.initialize()
    tools_response = client.list_tools()
    call_response = None
    if call_tool:
        call_response = client.call_tool(call_tool, arguments or {})
    result: Dict[str, Any] = {
        "endpoint": endpoint,
        "initialize": init_response,
        "tools": tools_response,
        "call": call_response,
    }
    if manifest is not None:
        result["manifest"] = manifest
    return result


def _print_rpc_result(response: Any) -> int:
    if isinstance(response, dict) and "result" in response:
        result = response["result"]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if isinstance(result, dict) and result.get("isError"):
            return 1
        return 0
    if isinstance(response, dict) and "error" in response:
        print(json.dumps({"error": response["error"]}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(response, ensure_ascii=False, indent=2))
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Discover and call the Al-Maktaba MCP HTTP endpoint",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--base-url", help="service base URL; discovers /.well-known/mcp.json")
    target.add_argument("--url", help="direct MCP endpoint URL (e.g. http://127.0.0.1:8080/mcp)")
    parser.add_argument("--list", action="store_true", dest="list_tools", help="print the tool list as JSON")
    parser.add_argument("--call", dest="call_tool", help="call a tool by name")
    parser.add_argument("--args", default="{}", help="JSON object of tool arguments (with --call)")
    parser.add_argument("--timeout", type=float, default=20.0, help="HTTP timeout in seconds")
    parser.add_argument("--protocol", default=DEFAULT_PROTOCOL, help="MCP protocol version to request")
    args = parser.parse_args(argv)

    try:
        arguments = parse_args_json(args.args)
        result = run_discover(
            base_url=args.base_url,
            url=args.url,
            list_tools=args.list_tools,
            call_tool=args.call_tool,
            arguments=arguments,
            timeout=args.timeout,
            protocol=args.protocol,
        )
    except (DiscoveryError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    if result["initialize"] is None or (
        isinstance(result["initialize"], dict) and "error" in result["initialize"]
    ):
        return _print_rpc_result(result["initialize"])

    if args.call_tool:
        return _print_rpc_result(result["call"])
    return _print_rpc_result(result["tools"])


if __name__ == "__main__":
    raise SystemExit(main())
