"""JSON-RPC protocol handlers for MCP and A2A (stdlib only).

This module contains transport-independent payload handling plus discovery
documents.  The HTTP layer owns request limits, Origin checks, bearer-token
authentication, response status codes, and ``A2A-Version``/MCP header checks.

MCP
---
``handle_mcp`` supports the stateless ``2026-07-28`` protocol (no initialize
handshake) and the legacy ``2025-11-25`` / ``2024-11-05`` initialize flow.
Responses are plain JSON-RPC 2.0 objects; no SSE stream is required.

A2A
---
``handle_a2a`` implements the unary A2A v1.0.1 JSON-RPC binding
(``SendMessage``, ``GetTask``, ``CancelTask``) plus legacy method aliases.
Streaming methods are rejected because the Agent Card advertises
``capabilities.streaming = false``.
"""
from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Service identity
# ---------------------------------------------------------------------------

SERVER_NAME = "al-maktaba-catalog"
SERVICE_VERSION = "0.1.0"
SERVICE_DESCRIPTION = (
    "Al-Maktaba al-Basiqa catalog, archived library reader, reading actions, "
    "and collection tools."
)

# ---------------------------------------------------------------------------
# MCP constants
# ---------------------------------------------------------------------------

MCP_PROTOCOL_VERSIONS = ("2026-07-28", "2025-11-25", "2024-11-05")
MCP_CURRENT_PROTOCOL_VERSION = MCP_PROTOCOL_VERSIONS[0]
MCP_LATEST_LEGACY_PROTOCOL_VERSION = "2025-11-25"

MCP_PROTOCOL_VERSION_META = "io.modelcontextprotocol/protocolVersion"
MCP_SERVER_INFO_META = "io.modelcontextprotocol/serverInfo"
MCP_SERVER_INFO: Dict[str, str] = {"name": SERVER_NAME, "version": SERVICE_VERSION}
MCP_SERVER_INSTRUCTIONS = (
    "Search the Al-Maktaba catalog and archived library, read book pages, "
    "curate collections, and generate EPUB, PDF, or audio artifacts."
)

# ---------------------------------------------------------------------------
# A2A constants
# ---------------------------------------------------------------------------

A2A_PROTOCOL_VERSION = "1.0"
A2A_AGENT_NAME = "Al-Maktaba Assistant"
A2A_AGENT_VERSION = SERVICE_VERSION
A2A_AGENT_DESCRIPTION = (
    "Research assistant and collection curator for the Al-Maktaba al-Basiqa "
    "Islamic library catalog."
)
A2A_AGENT_CARD_PATH = "/.well-known/agent-card.json"
A2A_ENDPOINT_PATH = "/a2a"

TASK_STATE_UNSPECIFIED = "TASK_STATE_UNSPECIFIED"
TASK_STATE_SUBMITTED = "TASK_STATE_SUBMITTED"
TASK_STATE_WORKING = "TASK_STATE_WORKING"
TASK_STATE_COMPLETED = "TASK_STATE_COMPLETED"
TASK_STATE_FAILED = "TASK_STATE_FAILED"
TASK_STATE_CANCELED = "TASK_STATE_CANCELED"
TASK_STATE_INPUT_REQUIRED = "TASK_STATE_INPUT_REQUIRED"
TASK_STATE_REJECTED = "TASK_STATE_REJECTED"
TASK_STATE_AUTH_REQUIRED = "TASK_STATE_AUTH_REQUIRED"

_TASK_STATE_ALIASES = {
    "UNSPECIFIED": TASK_STATE_UNSPECIFIED,
    "SUBMITTED": TASK_STATE_SUBMITTED,
    "WORKING": TASK_STATE_WORKING,
    "COMPLETED": TASK_STATE_COMPLETED,
    "FAILED": TASK_STATE_FAILED,
    "CANCELED": TASK_STATE_CANCELED,
    "CANCELLED": TASK_STATE_CANCELED,
    "INPUT_REQUIRED": TASK_STATE_INPUT_REQUIRED,
    "INPUTREQUIRED": TASK_STATE_INPUT_REQUIRED,
    "REJECTED": TASK_STATE_REJECTED,
    "AUTH_REQUIRED": TASK_STATE_AUTH_REQUIRED,
    "AUTHREQUIRED": TASK_STATE_AUTH_REQUIRED,
}

_A2A_METHOD_ALIASES = {
    "SendMessage": "SendMessage",
    "message/send": "SendMessage",
    "tasks/send": "SendMessage",
    "GetTask": "GetTask",
    "tasks/get": "GetTask",
    "CancelTask": "CancelTask",
    "tasks/cancel": "CancelTask",
}

_A2A_STREAMING_METHODS = {
    "SendStreamingMessage",
    "message/stream",
    "SubscribeToTask",
    "tasks/sendSubscribe",
    "tasks/resubscribe",
}

_TASK_STORE_CREATE_METHODS = ("create", "a2a_create_task")
_TASK_STORE_GET_METHODS = ("get", "a2a_get_task")
_TASK_STORE_CANCEL_METHODS = ("cancel", "a2a_cancel_task")


# ---------------------------------------------------------------------------
# Shared JSON-RPC helpers
# ---------------------------------------------------------------------------


class _InvalidParams(ValueError):
    """Raised internally when a request has invalid method parameters."""


def _rpc_result(req_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str, data: Any = None) -> Dict[str, Any]:
    error: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": error}


def _valid_rpc_id(value: Any) -> bool:
    if value is None or isinstance(value, str):
        return True
    if isinstance(value, bool):
        return False
    return isinstance(value, (int, float))


def _parse_payload(payload: Any) -> tuple[Any, Optional[Dict[str, Any]]]:
    """Decode raw JSON when needed, returning (value, parse_error)."""
    if isinstance(payload, (bytes, bytearray)):
        try:
            text = bytes(payload).decode("utf-8")
        except UnicodeDecodeError:
            return None, _rpc_error(None, -32700, "Parse error: invalid UTF-8")
        try:
            return json.loads(text), None
        except json.JSONDecodeError as exc:
            return None, _rpc_error(None, -32700, f"Parse error: {exc.msg}")
    if isinstance(payload, str):
        try:
            return json.loads(payload), None
        except json.JSONDecodeError as exc:
            return None, _rpc_error(None, -32700, f"Parse error: {exc.msg}")
    return payload, None


def _as_mapping(value: Any) -> Optional[Dict[str, Any]]:
    if isinstance(value, Mapping):
        return dict(value)
    return None


# ---------------------------------------------------------------------------
# MCP
# ---------------------------------------------------------------------------


def _mcp_params(raw_params: Any) -> Optional[Dict[str, Any]]:
    if raw_params is None:
        return {}
    if isinstance(raw_params, Mapping):
        return dict(raw_params)
    return None


def _mcp_resolve_version(params: Mapping[str, Any], protocol_version: Any) -> Optional[str]:
    """Choose the protocol version: explicit argument, then request _meta."""
    if isinstance(protocol_version, str) and protocol_version.strip():
        return protocol_version.strip()
    meta = params.get("_meta")
    if isinstance(meta, Mapping):
        for key in (MCP_PROTOCOL_VERSION_META, "protocolVersion", "protocol_version"):
            value = meta.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _mcp_is_modern(version: Optional[str]) -> bool:
    if not version:
        return True
    # ISO dates sort chronologically; future versions are treated as modern.
    return version >= MCP_CURRENT_PROTOCOL_VERSION


def _mcp_tools(executor: Any) -> List[Dict[str, Any]]:
    tools = executor.list_tools()
    if tools is None:
        return []
    if not isinstance(tools, (list, tuple)):
        tools = list(tools)
    return [dict(tool) if isinstance(tool, Mapping) else tool for tool in tools]


def _mcp_tool_names(tools: List[Any]) -> set[str]:
    return {
        str(tool["name"])
        for tool in tools
        if isinstance(tool, Mapping) and isinstance(tool.get("name"), str)
    }


def _mcp_initialize_result(params: Mapping[str, Any], protocol_version: Any) -> Dict[str, Any]:
    requested = params.get("protocolVersion")
    if not isinstance(requested, str) or not requested.strip():
        requested = protocol_version if isinstance(protocol_version, str) else None
    negotiated = requested if requested in MCP_PROTOCOL_VERSIONS else MCP_LATEST_LEGACY_PROTOCOL_VERSION
    return {
        "protocolVersion": negotiated,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": dict(MCP_SERVER_INFO),
        "instructions": MCP_SERVER_INSTRUCTIONS,
    }


def _mcp_discover_result() -> Dict[str, Any]:
    return {
        "resultType": "complete",
        "supportedVersions": [MCP_CURRENT_PROTOCOL_VERSION],
        "capabilities": {"tools": {}},
        "instructions": MCP_SERVER_INSTRUCTIONS,
        "_meta": {MCP_SERVER_INFO_META: dict(MCP_SERVER_INFO)},
        "ttlMs": 0,
        "cacheScope": "private",
    }


def _mcp_call_tool(
    req_id: Any,
    params: Mapping[str, Any],
    executor: Any,
    modern: bool,
) -> Dict[str, Any]:
    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        return _rpc_error(req_id, -32602, "Invalid params: tool name is required")
    arguments = params.get("arguments", {})
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, Mapping):
        return _rpc_error(req_id, -32602, "Invalid params: arguments must be an object")

    # Resolve unknown tools before invoking the executor so KeyError from the
    # executor is reserved for genuine tool failures.
    tools = _mcp_tools(executor)
    if name not in _mcp_tool_names(tools):
        return _rpc_error(req_id, -32602, f"Unknown tool: {name}")

    try:
        result = executor.call_tool(name, dict(arguments))
    except Exception as exc:  # noqa: BLE001 - tool failures are reported in-band
        logger.debug("MCP tool %s failed: %s", name, exc)
        text = json.dumps(
            {"error": str(exc) or type(exc).__name__},
            ensure_ascii=False,
        )
        payload: Dict[str, Any] = {
            "content": [{"type": "text", "text": text}],
            "isError": True,
        }
        if modern:
            payload["resultType"] = "complete"
        return _rpc_result(req_id, payload)

    try:
        text = json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        return _rpc_error(req_id, -32603, f"Internal error: tool result is not JSON-serializable: {exc}")
    payload = {
        "content": [{"type": "text", "text": text}],
        "isError": False,
    }
    if modern:
        payload["resultType"] = "complete"
    return _rpc_result(req_id, payload)


def _dispatch_mcp(
    req_id: Any,
    method: str,
    params: Dict[str, Any],
    *,
    executor: Any,
    protocol_version: Any,
) -> Optional[Dict[str, Any]]:
    version = _mcp_resolve_version(params, protocol_version)
    modern = _mcp_is_modern(version)

    if method == "initialize":
        return _rpc_result(req_id, _mcp_initialize_result(params, protocol_version))
    if method.startswith("notifications/"):
        return None

    if method == "ping":
        return _rpc_result(req_id, {"resultType": "complete"} if modern else {})

    if method == "tools/list":
        result: Dict[str, Any] = {"tools": _mcp_tools(executor)}
        if modern:
            result.update({"resultType": "complete", "ttlMs": 0, "cacheScope": "private"})
        return _rpc_result(req_id, result)

    if method == "tools/call":
        return _mcp_call_tool(req_id, params, executor, modern)

    if method == "resources/list":
        result = {"resources": []}
        if modern:
            result.update({"resultType": "complete", "ttlMs": 0, "cacheScope": "private"})
        return _rpc_result(req_id, result)

    if method == "prompts/list":
        result = {"prompts": []}
        if modern:
            result.update({"resultType": "complete", "ttlMs": 0, "cacheScope": "private"})
        return _rpc_result(req_id, result)

    if method == "server/discover":
        if not modern:
            return _rpc_error(req_id, -32601, f"Method not found: {method}")
        return _rpc_result(req_id, _mcp_discover_result())

    return _rpc_error(req_id, -32601, f"Method not found: {method}")


def _handle_mcp_message(
    message: Any,
    *,
    executor: Any,
    protocol_version: Any,
    user: Any,
) -> Optional[Dict[str, Any]]:
    if not isinstance(message, Mapping):
        return _rpc_error(None, -32600, "Invalid Request")
    # JSON-RPC notifications have no id and never receive a response.
    if "id" not in message:
        return None
    req_id = message.get("id")
    if not _valid_rpc_id(req_id):
        return _rpc_error(None, -32600, "Invalid Request")
    if message.get("jsonrpc") != "2.0":
        return _rpc_error(req_id, -32600, "Invalid Request: jsonrpc must be '2.0'")
    method = message.get("method")
    if not isinstance(method, str) or not method:
        return _rpc_error(req_id, -32600, "Invalid Request: method is required")
    params = _mcp_params(message.get("params"))
    if params is None:
        return _rpc_error(req_id, -32602, "Invalid params: params must be an object")
    # ``user`` is supplied by the HTTP auth layer; executor calls are already
    # scoped to the authenticated user/session.
    _ = user
    try:
        return _dispatch_mcp(
            req_id,
            method,
            params,
            executor=executor,
            protocol_version=protocol_version,
        )
    except Exception as exc:  # noqa: BLE001 - JSON-RPC internal error boundary
        logger.exception("Unhandled MCP error for method %s", method)
        return _rpc_error(req_id, -32603, f"Internal error: {exc}")


def handle_mcp(
    payload: Any,
    *,
    executor: Any,
    protocol_version: Optional[str] = None,
    user: Any = None,
) -> Optional[dict | list]:
    """Handle one JSON-RPC 2.0 message (or a batch) for MCP.

    ``payload`` may be a parsed dict/list or raw JSON string/bytes.  ``executor``
    must expose ``list_tools() -> list[dict]`` and
    ``call_tool(name, args: dict) -> Any``.  ``protocol_version`` is normally
    the value of the HTTP ``MCP-Protocol-Version`` header; when omitted, the
    request ``params._meta`` version is used and stateless ``2026-07-28`` is
    assumed.  ``user`` is reserved for the HTTP auth layer.
    """
    parsed, error = _parse_payload(payload)
    if error is not None:
        return error
    if isinstance(parsed, list):
        return handle_mcp_batch(
            parsed,
            executor=executor,
            protocol_version=protocol_version,
            user=user,
        )
    return _handle_mcp_message(
        parsed,
        executor=executor,
        protocol_version=protocol_version,
        user=user,
    )


MAX_RPC_BATCH = 20


def handle_mcp_batch(
    payload: Any,
    *,
    executor: Any,
    protocol_version: Optional[str] = None,
    user: Any = None,
) -> Optional[dict | list]:
    """Handle a JSON-RPC batch; notifications are omitted from the response.

    Returns ``None`` when every item in the batch is a notification or when the
    payload is a single notification.  An empty batch is an invalid request.
    """
    parsed, error = _parse_payload(payload)
    if error is not None:
        return error
    if not isinstance(parsed, list):
        if isinstance(parsed, Mapping):
            return _handle_mcp_message(
                parsed,
                executor=executor,
                protocol_version=protocol_version,
                user=user,
            )
        return _rpc_error(None, -32600, "Invalid Request")
    if not parsed or len(parsed) > MAX_RPC_BATCH:
        return _rpc_error(None, -32600, f"Invalid Request: a batch must contain 1 to {MAX_RPC_BATCH} calls")
    responses: List[Dict[str, Any]] = []
    for item in parsed:
        response = _handle_mcp_message(
            item,
            executor=executor,
            protocol_version=protocol_version,
            user=user,
        )
        if response is not None:
            responses.append(response)
    return responses if responses else None


def mcp_discovery_document(base_url: str, executor: Any) -> dict:
    """Return the public MCP manifest for ``base_url`` and tool executor."""
    base = (base_url or "").rstrip("/")
    endpoint = base + "/mcp"
    tools = _mcp_tools(executor)
    tool_names = [
        tool["name"]
        for tool in tools
        if isinstance(tool, Mapping) and isinstance(tool.get("name"), str)
    ]
    return {
        "name": SERVER_NAME,
        "display_name": "Al-Maktaba al-Basiqa",
        "version": SERVICE_VERSION,
        "description": SERVICE_DESCRIPTION,
        "endpoint": endpoint,
        "transport": "streamable-http",
        "protocol": MCP_CURRENT_PROTOCOL_VERSION,
        "protocolVersions": list(MCP_PROTOCOL_VERSIONS),
        "auth": {
            "type": "bearer",
            "scheme": "Bearer",
            "header": "Authorization",
            "description": "Send Authorization: Bearer <token> on every MCP request.",
        },
        "capabilities": {
            "tools": True,
            "resources": True,
            "prompts": False,
            "sse": False,
        },
        "tools": tools,
        "toolNames": tool_names,
        "discovery_url": base + "/.well-known/mcp.json",
        "instructions": MCP_SERVER_INSTRUCTIONS,
        "transportInfo": {
            "type": "streamable-http",
            "contentType": "application/json",
            "sse": False,
            "stateless": True,
            "legacyInitialize": True,
        },
    }


# ---------------------------------------------------------------------------
# A2A helpers
# ---------------------------------------------------------------------------


def a2a_agent_card(base_url: str) -> dict:
    """Return the A2A v1.0.1 Agent Card (public, no secrets)."""
    base = (base_url or "").rstrip("/")
    endpoint = base + A2A_ENDPOINT_PATH
    provider_url = base or "/"
    return {
        "name": A2A_AGENT_NAME,
        "description": A2A_AGENT_DESCRIPTION,
        "supportedInterfaces": [
            {
                "url": endpoint,
                "protocolBinding": "JSONRPC",
                "protocolVersion": A2A_PROTOCOL_VERSION,
            }
        ],
        # Compatibility aliases for clients still reading the v0.3 card shape.
        "url": endpoint,
        "protocolVersion": A2A_PROTOCOL_VERSION,
        "version": A2A_AGENT_VERSION,
        "provider": {
            "organization": "Al-Maktaba al-Basiqa",
            "url": provider_url,
        },
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": False,
            "extendedAgentCard": False,
        },
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "skills": [
            {
                "id": "catalog-research",
                "name": "Catalog and library research",
                "description": (
                    "Search the catalog, look inside archived books, read pages, "
                    "and answer questions with citations."
                ),
                "tags": ["catalog", "books", "library", "research", "tafsir", "hadith", "fiqh"],
                "examples": [
                    "Find books on Hanafi fiqh",
                    "Read page 12 of the archived book on tafsir",
                    "What does the library contain about Seerah?",
                ],
            },
            {
                "id": "collection-curation",
                "name": "Collection curation and export",
                "description": (
                    "Build and organize a reading collection, publish it, and "
                    "generate EPUB, PDF, audio, or video artifacts."
                ),
                "tags": ["collections", "curation", "library", "artifacts", "export"],
                "examples": [
                    "Create a collection of five books on prayer and note why each is useful",
                    "Summarize my collection and export it as an EPUB",
                    "Publish my collection as a shareable link",
                ],
            },
        ],
        "securitySchemes": {
            "bearerAuth": {
                "httpAuthSecurityScheme": {
                    "scheme": "bearer",
                    "description": "API token sent in Authorization: Bearer <token>.",
                },
                # Compatibility alias for v0.3 HTTP auth parsers.
                "type": "http",
                "scheme": "bearer",
            }
        },
        "securityRequirements": [
            {"schemes": {"bearerAuth": {"list": []}}},
        ],
        "security": [{"bearerAuth": []}],
    }


def _user_id_from(user: Any) -> Any:
    if isinstance(user, Mapping):
        for key in ("id", "user_id", "uid", "sub", "email"):
            value = user.get(key)
            if value is not None:
                return value
        return None
    if hasattr(user, "id") and not isinstance(user, (str, bytes, int)):
        return getattr(user, "id")
    return user


def _first_text(*values: Any) -> Optional[str]:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _extract_message_text(message: Mapping[str, Any]) -> str:
    parts = message.get("parts")
    if not isinstance(parts, (list, tuple)) or not parts:
        raise _InvalidParams("Invalid params: message.parts must be a non-empty list")
    texts: List[str] = []
    for index, part in enumerate(parts):
        if not isinstance(part, Mapping):
            raise _InvalidParams(f"Invalid params: message.parts[{index}] must be an object")
        part_kind = part.get("kind", part.get("type"))
        if part_kind is not None and (not isinstance(part_kind, str) or part_kind.lower() != "text"):
            raise _InvalidParams(
                f"Invalid params: message.parts[{index}] must be a text part"
            )
        if "kind" in part and part.get("kind") not in (None, "text"):
            raise _InvalidParams(
                f"Invalid params: message.parts[{index}] must be a text part"
            )
        if "type" in part and part.get("type") not in (None, "text"):
            raise _InvalidParams(
                f"Invalid params: message.parts[{index}] must be a text part"
            )
        text = part.get("text")
        if not isinstance(text, str):
            raise _InvalidParams(f"Invalid params: message.parts[{index}].text must be a string")
        if text.strip():
            texts.append(text)
    joined = "\n".join(texts).strip()
    if not joined:
        raise _InvalidParams("Invalid params: message text is empty")
    return joined


def _normalize_task_state(state: Any) -> str:
    text = str(state or "").strip()
    if not text:
        return TASK_STATE_UNSPECIFIED
    upper = text.upper().replace("-", "_").replace(" ", "_")
    if upper.startswith("TASK_STATE_"):
        return upper
    return _TASK_STATE_ALIASES.get(upper, upper)


def _iso_timestamp(value: Any) -> Optional[str]:
    if isinstance(value, str):
        return value if value.strip() else None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            dt = datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
        return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return None


def _absolute_url(url: Any, base_url: str) -> Optional[str]:
    if not isinstance(url, str) or not url:
        return None
    if url.startswith("/") and not url.startswith("//") and base_url:
        return base_url.rstrip("/") + url
    return url


def _normalize_output_part(part: Any, base_url: str) -> Optional[Dict[str, Any]]:
    if isinstance(part, str):
        return {"text": part}
    if not isinstance(part, Mapping):
        return None
    item: Dict[str, Any] = {}
    if "text" in part:
        value = part.get("text")
        item["text"] = "" if value is None else str(value)
    elif "raw" in part:
        item["raw"] = part.get("raw")
    elif "url" in part:
        url = _absolute_url(part.get("url"), base_url)
        if url:
            item["url"] = url
    elif "data" in part:
        item["data"] = part.get("data")
    else:
        payload = {
            key: value
            for key, value in part.items()
            if key not in ("kind", "type", "filename", "mediaType", "mimeType", "mime", "metadata")
        }
        item["data"] = payload or {"value": None}
    filename = part.get("filename")
    if isinstance(filename, str) and filename:
        item["filename"] = filename
    media_type = part.get("mediaType") or part.get("mimeType") or part.get("mime")
    if isinstance(media_type, str) and media_type:
        item["mediaType"] = media_type
    metadata = part.get("metadata")
    if isinstance(metadata, Mapping):
        item["metadata"] = dict(metadata)
    return item


def _artifact_part_from_fields(raw: Mapping[str, Any], base_url: str) -> Dict[str, Any]:
    part: Dict[str, Any] = {}
    url = _absolute_url(raw.get("absolute_url") or raw.get("url") or raw.get("href"), base_url)
    if url:
        part["url"] = url
    elif "text" in raw:
        value = raw.get("text")
        part["text"] = "" if value is None else str(value)
    elif isinstance(raw.get("content"), str):
        part["text"] = raw["content"]
    elif "data" in raw:
        part["data"] = raw.get("data")
    else:
        data = {
            key: raw[key]
            for key in ("id", "kind", "title", "name", "filename", "mime", "size", "description")
            if raw.get(key) is not None
        }
        if raw.get("file_path"):
            data["hasFile"] = True
        part["data"] = data
    filename = raw.get("filename")
    if isinstance(filename, str) and filename:
        part["filename"] = filename
    media_type = raw.get("mediaType") or raw.get("mimeType") or raw.get("mime")
    if isinstance(media_type, str) and media_type:
        part["mediaType"] = media_type
    return part


def _normalize_artifacts(raw_artifacts: Any, base_url: str = "") -> List[Dict[str, Any]]:
    if raw_artifacts is None:
        items: List[Any] = []
    elif isinstance(raw_artifacts, (list, tuple)):
        items = list(raw_artifacts)
    elif isinstance(raw_artifacts, (str, Mapping)):
        items = [raw_artifacts]
    else:
        items = []

    normalized: List[Dict[str, Any]] = []
    for index, raw in enumerate(items, 1):
        if raw is None:
            continue
        if isinstance(raw, str):
            normalized.append(
                {
                    "artifactId": str(uuid.uuid4()),
                    "name": f"artifact-{index}",
                    "parts": [{"text": raw}],
                }
            )
            continue
        if not isinstance(raw, Mapping):
            normalized.append(
                {
                    "artifactId": str(uuid.uuid4()),
                    "name": f"artifact-{index}",
                    "parts": [{"data": {"value": raw}}],
                }
            )
            continue

        raw_parts = raw.get("parts")
        if isinstance(raw_parts, (list, tuple)):
            parts = [
                part
                for part in (_normalize_output_part(item, base_url) for item in raw_parts)
                if part is not None
            ]
            if not parts:
                continue
        else:
            parts = [_artifact_part_from_fields(raw, base_url)]

        artifact_id = raw.get("artifactId") or raw.get("id") or str(uuid.uuid4())
        name = raw.get("name") or raw.get("title") or raw.get("filename") or f"artifact-{index}"
        artifact: Dict[str, Any] = {
            "artifactId": str(artifact_id),
            "name": str(name),
            "parts": parts,
        }
        description = raw.get("description")
        if isinstance(description, str) and description:
            artifact["description"] = description

        metadata: Dict[str, Any] = {}
        if isinstance(raw.get("metadata"), Mapping):
            metadata.update(dict(raw["metadata"]))
        if isinstance(raw.get("meta"), Mapping):
            for key, value in raw["meta"].items():
                metadata.setdefault(key, value)
        for key in ("kind", "size"):
            if raw.get(key) is not None:
                metadata.setdefault(key, raw[key])
        if metadata:
            artifact["metadata"] = metadata
        normalized.append(artifact)
    return normalized


def _task_metadata(source: Any) -> Dict[str, Any]:
    if not isinstance(source, Mapping):
        return {}
    metadata: Dict[str, Any] = {}
    session_id = source.get("session_id")
    if session_id:
        metadata["session_id"] = str(session_id)
    if "tool_events" in source and source.get("tool_events") is not None:
        events = source.get("tool_events")
        metadata["tool_events"] = list(events) if isinstance(events, (list, tuple)) else events
    return metadata


def _normalize_task(
    raw_task: Any,
    *,
    base_url: str,
    context_id: Optional[str] = None,
    artifacts: Optional[List[Dict[str, Any]]] = None,
    result: Optional[Mapping[str, Any]] = None,
    default_state: Optional[str] = None,
) -> Dict[str, Any]:
    if not isinstance(raw_task, Mapping):
        raise ValueError("task store returned a non-object task")
    task_id = raw_task.get("id") or raw_task.get("taskId")
    if not task_id:
        raise ValueError("task store returned a task without an id")

    stored_result = raw_task.get("result") if isinstance(raw_task.get("result"), Mapping) else {}
    result_sources = [stored_result]
    if isinstance(result, Mapping):
        result_sources.append(result)

    raw_status = raw_task.get("status")
    status_out: Dict[str, Any] = {}
    if isinstance(raw_status, Mapping):
        status_out.update(dict(raw_status))
        raw_state = status_out.get("state")
        if raw_state is None:
            raw_state = raw_task.get("state")
    elif isinstance(raw_status, str):
        raw_state = raw_status
    else:
        raw_state = raw_task.get("state")

    if raw_state is not None and str(raw_state).strip():
        status_out["state"] = _normalize_task_state(raw_state)
    elif default_state:
        status_out["state"] = _normalize_task_state(default_state)
    else:
        status_out.setdefault("state", TASK_STATE_UNSPECIFIED)

    if not status_out.get("timestamp"):
        timestamp = _iso_timestamp(raw_task.get("updated_at")) or _iso_timestamp(raw_task.get("created_at"))
        if timestamp:
            status_out["timestamp"] = timestamp

    artifact_candidates = [
        raw_task.get("artifacts"),
        stored_result.get("artifacts"),
        artifacts,
    ]
    raw_artifacts: Any = []
    for candidate in artifact_candidates:
        if candidate:
            raw_artifacts = candidate
            break
    task_artifacts = _normalize_artifacts(raw_artifacts, base_url)

    metadata: Dict[str, Any] = {}
    if isinstance(raw_task.get("metadata"), Mapping):
        metadata.update(dict(raw_task["metadata"]))
    session_id = raw_task.get("session_id")
    if session_id:
        metadata.setdefault("session_id", str(session_id))
    for source in result_sources:
        for key, value in _task_metadata(source).items():
            metadata.setdefault(key, value)

    resolved_context = (
        _first_text(
            raw_task.get("contextId"),
            raw_task.get("context_id"),
            raw_task.get("session_id"),
            stored_result.get("session_id"),
        )
        or context_id
    )
    for source in result_sources:
        if resolved_context:
            break
        resolved_context = _first_text(source.get("session_id"))

    task: Dict[str, Any] = {"id": str(task_id)}
    if resolved_context:
        task["contextId"] = str(resolved_context)
    task["status"] = status_out
    task["artifacts"] = task_artifacts
    if isinstance(raw_task.get("history"), list):
        task["history"] = raw_task["history"]
    if metadata:
        task["metadata"] = metadata
    return task


def _call_store(store: Any, method_names: tuple[str, ...], *args: Any) -> Any:
    for method_name in method_names:
        method = getattr(store, method_name, None)
        if callable(method):
            return method(*args)
    raise AttributeError(
        "task_store must provide one of: " + ", ".join(method_names)
    )


def _reply_artifact(reply: str) -> Dict[str, Any]:
    return {
        "artifactId": str(uuid.uuid4()),
        "name": "reply",
        "parts": [{"text": reply}],
    }


def _a2a_send_message(
    req_id: Any,
    params: Mapping[str, Any],
    *,
    service: Any,
    task_store: Any,
    user: Any,
    user_id: Any,
    base_url: str,
) -> Dict[str, Any]:
    message = params.get("message")
    if not isinstance(message, Mapping):
        return _rpc_error(req_id, -32602, "Invalid params: message must be an object")
    for field in ("contextId", "taskId", "messageId"):
        value = message.get(field)
        if value is not None and not isinstance(value, str):
            return _rpc_error(req_id, -32602, f"Invalid params: message.{field} must be a string")
    for field in ("contextId", "taskId", "context_id", "task_id", "sessionId", "messageId"):
        value = params.get(field)
        if value is not None and not isinstance(value, str):
            return _rpc_error(req_id, -32602, f"Invalid params: {field} must be a string")
    role = message.get("role")
    if role is not None and not isinstance(role, str):
        return _rpc_error(req_id, -32602, "Invalid params: message.role must be a string")

    try:
        text = _extract_message_text(message)
    except _InvalidParams as exc:
        return _rpc_error(req_id, -32602, str(exc))

    context_id = _first_text(
        message.get("contextId"),
        params.get("contextId"),
        message.get("sessionId"),
        params.get("sessionId"),
        params.get("context_id"),
    )
    incoming_task_id = _first_text(
        message.get("taskId"),
        params.get("taskId"),
        params.get("task_id"),
        params.get("id"),
    )
    message_id = (
        _first_text(message.get("messageId"), message.get("message_id"), params.get("messageId"))
        or str(uuid.uuid4())
    )

    metadata: Dict[str, Any] = {}
    if isinstance(message.get("metadata"), Mapping):
        metadata.update(dict(message["metadata"]))
    if isinstance(params.get("metadata"), Mapping):
        metadata.update(dict(params["metadata"]))

    base = (base_url or "").rstrip("/")
    context: Dict[str, Any] = {
        "user": user,
        "user_id": user_id,
        "contextId": context_id,
        "context_id": context_id,
        "taskId": incoming_task_id,
        "task_id": incoming_task_id,
        "messageId": message_id,
        "message_id": message_id,
        "metadata": metadata,
        "baseUrl": base,
        "base_url": base,
    }

    try:
        raw_result = service.handle_message(text, context)
    except Exception as exc:  # noqa: BLE001 - JSON-RPC internal error boundary
        logger.exception("A2A service failed while handling message")
        return _rpc_error(req_id, -32603, f"Internal error: {exc}")
    if not isinstance(raw_result, Mapping):
        return _rpc_error(req_id, -32603, "Internal error: service returned a non-object result")
    result = dict(raw_result)

    reply_value = result.get("reply", "")
    reply = "" if reply_value is None else str(reply_value)
    session_value = result.get("session_id")
    session_id = str(session_value) if session_value is not None and str(session_value) else None

    if not context_id:
        context_id = session_id or str(uuid.uuid4())
        context["contextId"] = context_id
        context["context_id"] = context_id

    raw_artifacts = result.get("artifacts")
    if raw_artifacts is None and result.get("artifact") is not None:
        raw_artifacts = [result["artifact"]]
    service_artifacts = _normalize_artifacts(raw_artifacts, base)

    task_artifacts: List[Dict[str, Any]] = []
    if reply:
        task_artifacts.append(_reply_artifact(reply))
    task_artifacts.extend(service_artifacts)

    try:
        created = _call_store(
            task_store,
            _TASK_STORE_CREATE_METHODS,
            user_id,
            text,
            context,
            result,
            task_artifacts,
        )
    except Exception as exc:  # noqa: BLE001 - JSON-RPC internal error boundary
        logger.exception("A2A task store failed to create a task")
        return _rpc_error(req_id, -32603, f"Internal error: {exc}")
    if created is None:
        return _rpc_error(req_id, -32603, "Internal error: task store returned no task")

    try:
        task = _normalize_task(
            created,
            base_url=base,
            context_id=context_id,
            artifacts=task_artifacts,
            result=result,
            default_state=TASK_STATE_COMPLETED,
        )
    except Exception as exc:  # noqa: BLE001 - JSON-RPC internal error boundary
        logger.exception("A2A task store returned an invalid task")
        return _rpc_error(req_id, -32603, f"Internal error: {exc}")
    return _rpc_result(req_id, {"task": task})


def _a2a_task_id(params: Mapping[str, Any]) -> str:
    for key in ("id", "taskId", "task_id"):
        if key not in params:
            continue
        value = params.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        raise _InvalidParams(f"Invalid params: {key} must be a non-empty string")
    raise _InvalidParams("Invalid params: task id is required")


def _a2a_get_task(
    req_id: Any,
    params: Mapping[str, Any],
    *,
    task_store: Any,
    user_id: Any,
    base_url: str,
) -> Dict[str, Any]:
    try:
        task_id = _a2a_task_id(params)
    except _InvalidParams as exc:
        return _rpc_error(req_id, -32602, str(exc))
    try:
        raw_task = _call_store(task_store, _TASK_STORE_GET_METHODS, task_id, user_id)
    except Exception as exc:  # noqa: BLE001 - JSON-RPC internal error boundary
        logger.exception("A2A task store failed to get task %s", task_id)
        return _rpc_error(req_id, -32603, f"Internal error: {exc}")
    if raw_task is None:
        return _rpc_error(req_id, -32001, f"Task not found: {task_id}")
    try:
        task = _normalize_task(raw_task, base_url=base_url)
    except Exception as exc:  # noqa: BLE001 - JSON-RPC internal error boundary
        logger.exception("A2A task store returned an invalid task")
        return _rpc_error(req_id, -32603, f"Internal error: {exc}")
    return _rpc_result(req_id, task)


def _a2a_cancel_task(
    req_id: Any,
    params: Mapping[str, Any],
    *,
    task_store: Any,
    user_id: Any,
    base_url: str,
) -> Dict[str, Any]:
    try:
        task_id = _a2a_task_id(params)
    except _InvalidParams as exc:
        return _rpc_error(req_id, -32602, str(exc))
    try:
        raw_task = _call_store(task_store, _TASK_STORE_CANCEL_METHODS, task_id, user_id)
        if raw_task is None:
            existing = _call_store(task_store, _TASK_STORE_GET_METHODS, task_id, user_id)
            if existing is None:
                return _rpc_error(req_id, -32001, f"Task not found: {task_id}")
            return _rpc_error(req_id, -32002, f"Task cannot be canceled: {task_id}")
    except Exception as exc:  # noqa: BLE001 - JSON-RPC internal error boundary
        logger.exception("A2A task store failed to cancel task %s", task_id)
        return _rpc_error(req_id, -32603, f"Internal error: {exc}")
    try:
        task = _normalize_task(raw_task, base_url=base_url)
    except Exception as exc:  # noqa: BLE001 - JSON-RPC internal error boundary
        logger.exception("A2A task store returned an invalid task")
        return _rpc_error(req_id, -32603, f"Internal error: {exc}")
    return _rpc_result(req_id, task)


def _dispatch_a2a(
    req_id: Any,
    method: str,
    params: Mapping[str, Any],
    *,
    service: Any,
    task_store: Any,
    user: Any,
    user_id: Any,
    base_url: str,
) -> Dict[str, Any]:
    if method in _A2A_STREAMING_METHODS:
        return _rpc_error(
            req_id,
            -32601,
            "Method not found: streaming is not supported (capabilities.streaming=false)",
        )
    canonical = _A2A_METHOD_ALIASES.get(method)
    if canonical is None:
        return _rpc_error(req_id, -32601, f"Method not found: {method}")
    if canonical == "SendMessage":
        return _a2a_send_message(
            req_id,
            params,
            service=service,
            task_store=task_store,
            user=user,
            user_id=user_id,
            base_url=base_url,
        )
    if canonical == "GetTask":
        return _a2a_get_task(
            req_id,
            params,
            task_store=task_store,
            user_id=user_id,
            base_url=base_url,
        )
    return _a2a_cancel_task(
        req_id,
        params,
        task_store=task_store,
        user_id=user_id,
        base_url=base_url,
    )


def _handle_a2a_message(
    message: Any,
    *,
    service: Any,
    task_store: Any,
    user: Any,
    user_id: Any,
    base_url: str,
    a2a_version: Optional[str],
) -> Optional[Dict[str, Any]]:
    if not isinstance(message, Mapping):
        return _rpc_error(None, -32600, "Invalid Request")
    if "id" not in message:
        return None
    req_id = message.get("id")
    if not _valid_rpc_id(req_id):
        return _rpc_error(None, -32600, "Invalid Request")
    if message.get("jsonrpc") != "2.0":
        return _rpc_error(req_id, -32600, "Invalid Request: jsonrpc must be '2.0'")
    method = message.get("method")
    if not isinstance(method, str) or not method:
        return _rpc_error(req_id, -32600, "Invalid Request: method is required")
    if a2a_version is not None and str(a2a_version).strip() != A2A_PROTOCOL_VERSION:
        return _rpc_error(
            req_id,
            -32009,
            "Unsupported A2A version",
            {"supported": [A2A_PROTOCOL_VERSION], "requested": a2a_version},
        )
    if method not in _A2A_METHOD_ALIASES and method not in _A2A_STREAMING_METHODS:
        return _rpc_error(req_id, -32601, f"Method not found: {method}")
    raw_params = message.get("params")
    if raw_params is None:
        params: Dict[str, Any] = {}
    elif isinstance(raw_params, Mapping):
        params = dict(raw_params)
    else:
        return _rpc_error(req_id, -32602, "Invalid params: params must be an object")
    try:
        return _dispatch_a2a(
            req_id,
            method,
            params,
            service=service,
            task_store=task_store,
            user=user,
            user_id=user_id,
            base_url=base_url,
        )
    except Exception as exc:  # noqa: BLE001 - JSON-RPC internal error boundary
        logger.exception("Unhandled A2A error for method %s", method)
        return _rpc_error(req_id, -32603, f"Internal error: {exc}")


def handle_a2a(
    payload: Any,
    *,
    service: Any,
    task_store: Any,
    user: Any,
    base_url: str,
    a2a_version: Optional[str] = None,
) -> Optional[dict | list]:
    """Handle A2A v1.0.1 JSON-RPC payloads (single message or batch).

    ``service`` must expose ``handle_message(text, context) -> dict`` with at
    least ``reply`` (and optionally ``session_id``, ``artifacts``,
    ``tool_events``).  ``task_store`` must expose
    ``create(user_id, text, context, result, artifacts)``,
    ``get(task_id, user_id)`` and ``cancel(task_id, user_id)``; the
    ``a2a_create_task``/``a2a_get_task``/``a2a_cancel_task`` names used by
    :class:`maktaba.accounts.AccountStore` are accepted as fallbacks.

    Bearer-token authentication is performed by the HTTP layer; ``user`` is the
    authenticated user record/id (a mapping's ``id``/``user_id`` is extracted
    for the task store and passed through to the service context).  When
    supplied, ``a2a_version`` must be ``"1.0"``; otherwise ``-32009`` is
    returned.  Pass ``None`` (the default) when the HTTP layer has already
    validated the ``A2A-Version`` header.
    """
    parsed, error = _parse_payload(payload)
    if error is not None:
        return error
    user_id = _user_id_from(user)

    def handle_one(item: Any) -> Optional[Dict[str, Any]]:
        return _handle_a2a_message(
            item,
            service=service,
            task_store=task_store,
            user=user,
            user_id=user_id,
            base_url=base_url,
            a2a_version=a2a_version,
        )

    if isinstance(parsed, list):
        if not parsed or len(parsed) > MAX_RPC_BATCH:
            return _rpc_error(None, -32600, f"Invalid Request: a batch must contain 1 to {MAX_RPC_BATCH} calls")
        responses: List[Dict[str, Any]] = []
        for item in parsed:
            response = handle_one(item)
            if response is not None:
                responses.append(response)
        return responses if responses else None
    return handle_one(parsed)
