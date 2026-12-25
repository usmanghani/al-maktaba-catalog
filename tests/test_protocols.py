"""Tests for maktaba.protocols MCP and A2A handlers (no network)."""
from __future__ import annotations

import copy
import json
import logging
import unittest

from maktaba import protocols


_UNSET = object()
logging.getLogger(protocols.logger.name).addHandler(logging.NullHandler())
logging.getLogger(protocols.logger.name).propagate = False


def _rpc(method, params=None, req_id=1):
    message = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


def _meta(version="2026-07-28"):
    return {
        "_meta": {
            protocols.MCP_PROTOCOL_VERSION_META: version,
            "io.modelcontextprotocol/clientCapabilities": {},
        }
    }


class FakeExecutor:
    def __init__(self):
        self.tools = [
            {
                "name": "echo",
                "description": "Echo supplied text",
                "inputSchema": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            },
            {
                "name": "stats",
                "description": "Return catalog stats",
                "inputSchema": {"type": "object", "properties": {}},
            },
        ]
        self.calls = []
        self.fail_with = None
        self.list_error = None
        self.call_result = _UNSET

    def list_tools(self):
        if self.list_error is not None:
            raise self.list_error
        return copy.deepcopy(self.tools)

    def call_tool(self, name, args):
        self.calls.append((name, copy.deepcopy(args)))
        if self.fail_with is not None:
            raise self.fail_with
        if self.call_result is not _UNSET:
            return self.call_result
        if name == "echo":
            return {"echo": args.get("text"), "note": "سلام"}
        return {"tool": name, "args": args}


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.executor = FakeExecutor()

    def call(self, payload, **kwargs):
        return protocols.handle_mcp(payload, executor=self.executor, **kwargs)

    # ---- discovery and modern stateless flow ----------------------------
    def test_protocol_versions_constant(self):
        self.assertEqual(
            protocols.MCP_PROTOCOL_VERSIONS,
            ("2026-07-28", "2025-11-25", "2024-11-05"),
        )

    def test_stateless_server_discover_without_initialize(self):
        response = self.call(_rpc(
            "server/discover",
            _meta("2026-07-28"),
            req_id="d1",
        ))
        self.assertEqual(response["jsonrpc"], "2.0")
        self.assertEqual(response["id"], "d1")
        result = response["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertEqual(result["supportedVersions"], ["2026-07-28"])
        self.assertEqual(result["capabilities"], {"tools": {}})
        self.assertIn("instructions", result)
        server_info = result["_meta"]["io.modelcontextprotocol/serverInfo"]
        self.assertEqual(server_info["name"], protocols.SERVER_NAME)
        self.assertEqual(server_info["version"], protocols.SERVICE_VERSION)
        self.assertEqual(result["ttlMs"], 0)
        self.assertEqual(result["cacheScope"], "private")
        self.assertEqual(self.executor.calls, [])

    def test_modern_tools_list(self):
        response = self.call(_rpc("tools/list", _meta(), req_id=7))
        result = response["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertEqual(result["ttlMs"], 0)
        self.assertEqual(result["cacheScope"], "private")
        self.assertEqual([tool["name"] for tool in result["tools"]], ["echo", "stats"])
        for tool in result["tools"]:
            self.assertIn("description", tool)
            self.assertEqual(tool["inputSchema"]["type"], "object")

    def test_modern_tools_call_success_preserves_unicode(self):
        response = self.call(_rpc(
            "tools/call",
            {"name": "echo", "arguments": {"text": "fiqh"}, **_meta()},
            req_id=8,
        ))
        result = response["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertFalse(result["isError"])
        self.assertEqual(result["content"][0]["type"], "text")
        text = result["content"][0]["text"]
        self.assertIn("سلام", text)
        self.assertEqual(json.loads(text), {"echo": "fiqh", "note": "سلام"})
        self.assertEqual(self.executor.calls, [("echo", {"text": "fiqh"})])

    def test_protocol_version_argument_selects_era(self):
        modern = self.call(
            _rpc("tools/list"),
            protocol_version="2026-07-28",
        )["result"]
        self.assertEqual(modern["resultType"], "complete")

        legacy = self.call(
            _rpc("tools/list"),
            protocol_version="2025-11-25",
        )["result"]
        self.assertEqual(set(legacy), {"tools"})
        self.assertEqual([tool["name"] for tool in legacy["tools"]], ["echo", "stats"])

    def test_modern_ping(self):
        response = self.call(_rpc("ping", _meta(), req_id=2))
        self.assertEqual(response["result"], {"resultType": "complete"})

    # ---- legacy flow -----------------------------------------------------
    def test_legacy_initialize_notification_and_lists(self):
        init = self.call(_rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test-client", "version": "1.0"},
            },
            req_id=1,
        ))
        result = init["result"]
        self.assertEqual(result["protocolVersion"], "2024-11-05")
        self.assertEqual(result["capabilities"]["tools"], {"listChanged": False})
        self.assertEqual(result["serverInfo"]["name"], protocols.SERVER_NAME)
        self.assertIn("version", result["serverInfo"])

        self.assertIsNone(self.call({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(self.call(_rpc("notifications/initialized", req_id=2)))

        ping = self.call(_rpc("ping", req_id=3), protocol_version="2024-11-05")
        self.assertEqual(ping["result"], {})

        tools = self.call(
            _rpc("tools/list", req_id=4),
            protocol_version="2025-11-25",
        )["result"]
        self.assertEqual(set(tools), {"tools"})
        self.assertEqual([tool["name"] for tool in tools["tools"]], ["echo", "stats"])

        resources = self.call(
            _rpc("resources/list", req_id=5),
            protocol_version="2025-11-25",
        )["result"]
        self.assertEqual(resources, {"resources": []})
        prompts = self.call(
            _rpc("prompts/list", req_id=6),
            protocol_version="2025-11-25",
        )["result"]
        self.assertEqual(prompts, {"prompts": []})

    def test_legacy_initialize_falls_back_to_latest_supported_version(self):
        response = self.call(_rpc(
            "initialize",
            {"protocolVersion": "1900-01-01"},
        ))
        self.assertEqual(response["result"]["protocolVersion"], "2025-11-25")

    def test_legacy_tools_call_omits_modern_result_metadata(self):
        response = self.call(
            _rpc("tools/call", {"name": "echo", "arguments": {"text": "hi"}}),
            protocol_version="2024-11-05",
        )
        result = response["result"]
        self.assertNotIn("resultType", result)
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"])["echo"], "hi")

    # ---- errors and tool failure semantics -------------------------------
    def test_unknown_tool_is_invalid_params_and_not_invoked(self):
        response = self.call(_rpc(
            "tools/call",
            {"name": "missing_tool", "arguments": {}},
        ))
        self.assertEqual(response["error"]["code"], -32602)
        self.assertEqual(self.executor.calls, [])

    def test_invalid_tools_call_params(self):
        missing = self.call(_rpc("tools/call", {"arguments": {}}))
        self.assertEqual(missing["error"]["code"], -32602)
        empty = self.call(_rpc("tools/call", {"name": " ", "arguments": {}}))
        self.assertEqual(empty["error"]["code"], -32602)
        bad_args = self.call(_rpc("tools/call", {"name": "echo", "arguments": ["x"]}))
        self.assertEqual(bad_args["error"]["code"], -32602)
        bad_params = self.call(_rpc("tools/call", []))
        self.assertEqual(bad_params["error"]["code"], -32602)

    def test_tool_exception_becomes_is_error_result(self):
        self.executor.fail_with = RuntimeError("catalog exploded")
        response = self.call(_rpc(
            "tools/call",
            {"name": "echo", "arguments": {"text": "x"}},
        ))
        self.assertNotIn("error", response)
        result = response["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertTrue(result["isError"])
        self.assertEqual(
            json.loads(result["content"][0]["text"]),
            {"error": "catalog exploded"},
        )

    def test_invalid_requests_and_unknown_method(self):
        self.assertEqual(
            self.call(_rpc("unknown/method"))["error"]["code"],
            -32601,
        )
        self.assertEqual(
            self.call({"id": 1, "method": "ping"})["error"]["code"],
            -32600,
        )
        self.assertEqual(
            self.call({"jsonrpc": "2.0", "id": 1})["error"]["code"],
            -32600,
        )
        self.assertEqual(
            self.call({"jsonrpc": "2.0", "id": [1], "method": "ping"})["error"]["code"],
            -32600,
        )
        self.assertEqual(self.call("[]")["error"]["code"], -32600)
        self.assertEqual(self.call(42)["error"]["code"], -32600)
        self.assertEqual(
            self.call(
                _rpc("server/discover", _meta("2025-11-25")),
            )["error"]["code"],
            -32601,
        )

    def test_notifications_and_no_id_return_none(self):
        self.assertIsNone(self.call({"jsonrpc": "2.0", "method": "ping"}))
        self.assertIsNone(self.call({"jsonrpc": "2.0", "method": "tools/list"}))

    def test_internal_errors(self):
        self.executor.list_error = RuntimeError("registry unavailable")
        response = self.call(_rpc("tools/list"))
        self.assertEqual(response["error"]["code"], -32603)
        self.assertIn("registry unavailable", response["error"]["message"])

        self.executor.list_error = None
        self.executor.call_result = object()
        response = self.call(_rpc(
            "tools/call",
            {"name": "echo", "arguments": {}},
        ))
        self.assertEqual(response["error"]["code"], -32603)

    # ---- batches and parse errors ----------------------------------------
    def test_batch_filters_notifications_and_handles_errors(self):
        batch = [
            _rpc("tools/list", req_id=4),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            "not-an-object",
        ]
        responses = self.call(batch, protocol_version="2025-11-25")
        self.assertIsInstance(responses, list)
        self.assertEqual(len(responses), 2)
        self.assertEqual(responses[0]["id"], 4)
        self.assertIn("tools", responses[0]["result"])
        self.assertEqual(responses[1]["error"]["code"], -32600)

        self.assertIsNone(self.call([
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "method": "ping"},
        ]))
        empty = self.call([])
        self.assertEqual(empty["error"]["code"], -32600)

    def test_batch_helper_and_parse_errors(self):
        responses = protocols.handle_mcp_batch(
            [
                _rpc("ping", _meta("2026-07-28"), req_id=10),
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
            ],
            executor=self.executor,
        )
        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0]["id"], 10)

        bad = self.call("{not json")
        self.assertEqual(bad["id"], None)
        self.assertEqual(bad["error"]["code"], -32700)

        bad_batch = protocols.handle_mcp_batch(
            "[{not json", executor=self.executor,
        )
        self.assertEqual(bad_batch["error"]["code"], -32700)

    # ---- discovery manifest ----------------------------------------------
    def test_mcp_discovery_document(self):
        manifest = protocols.mcp_discovery_document(
            "https://catalog.example.org/",
            self.executor,
        )
        self.assertEqual(manifest["endpoint"], "https://catalog.example.org/mcp")
        self.assertEqual(manifest["transport"], "streamable-http")
        self.assertEqual(manifest["protocol"], "2026-07-28")
        self.assertEqual(
            manifest["protocolVersions"],
            ["2026-07-28", "2025-11-25", "2024-11-05"],
        )
        self.assertEqual(manifest["auth"]["type"], "bearer")
        self.assertEqual(manifest["auth"]["header"], "Authorization")
        self.assertEqual(manifest["toolNames"], ["echo", "stats"])
        self.assertEqual([tool["name"] for tool in manifest["tools"]], ["echo", "stats"])
        self.assertEqual(manifest["tools"][0]["inputSchema"]["type"], "object")
        self.assertFalse(manifest["capabilities"]["sse"])
        self.assertEqual(
            manifest["discovery_url"],
            "https://catalog.example.org/.well-known/mcp.json",
        )


class FakeService:
    def __init__(self, result=_UNSET, error=None):
        if result is _UNSET:
            result = {
                "reply": "Found three books on Hanafi fiqh.",
                "session_id": "sess-1",
                "artifacts": [
                    {
                        "id": "art_1",
                        "kind": "pdf",
                        "title": "Reading list",
                        "filename": "reading-list.pdf",
                        "mime": "application/pdf",
                        "url": "/api/artifacts/art_1/content",
                        "absolute_url": "https://agent.example/api/artifacts/art_1/content",
                        "size": 1234,
                    }
                ],
                "tool_events": [{"name": "search_catalog", "ok": True}],
            }
        self.result = result
        self.error = error
        self.calls = []

    def handle_message(self, text, context):
        self.calls.append((text, copy.deepcopy(context)))
        if self.error is not None:
            raise self.error
        if isinstance(self.result, dict):
            return copy.deepcopy(self.result)
        return self.result


class FakeTaskStore:
    """In-memory store matching the documented ``create/get/cancel`` API."""

    def __init__(self):
        self.tasks = {}
        self.next_id = 0
        self.create_calls = []

    def _next_task_id(self):
        self.next_id += 1
        return f"task_{self.next_id}"

    def create(self, user_id, text, context, result, artifacts):
        self.create_calls.append(
            {
                "user_id": user_id,
                "text": text,
                "context": copy.deepcopy(context),
                "result": copy.deepcopy(result),
                "artifacts": copy.deepcopy(artifacts),
            }
        )
        task_id = self._next_task_id()
        task = {
            "id": task_id,
            "contextId": context.get("context_id") or context.get("contextId") or f"ctx-{task_id}",
            "status": {
                "state": "completed",
                "timestamp": "2026-12-25T00:00:00.000Z",
            },
            "artifacts": copy.deepcopy(artifacts),
            "metadata": {
                "session_id": result.get("session_id"),
                "tool_events": result.get("tool_events") or [],
            },
        }
        self.tasks[task_id] = {
            "user_id": user_id,
            "task": task,
            "text": text,
            "context": copy.deepcopy(context),
            "result": copy.deepcopy(result),
        }
        return copy.deepcopy(task)

    def add_working_task(self, user_id, state="working", task_id="task_working"):
        task = {
            "id": task_id,
            "contextId": "ctx-working",
            "status": {"state": state, "timestamp": "2026-12-25T00:00:00.000Z"},
            "artifacts": [],
            "metadata": {},
        }
        self.tasks[task_id] = {
            "user_id": user_id,
            "task": task,
            "text": "",
            "context": {},
            "result": {},
        }
        return copy.deepcopy(task)

    def get(self, task_id, user_id):
        record = self.tasks.get(task_id)
        if record is None or record["user_id"] != user_id:
            return None
        return copy.deepcopy(record["task"])

    def cancel(self, task_id, user_id):
        record = self.tasks.get(task_id)
        if record is None or record["user_id"] != user_id:
            return None
        state = str(record["task"].get("status", {}).get("state", "")).upper()
        if state not in ("WORKING", "SUBMITTED"):
            return None
        record["task"]["status"]["state"] = "canceled"
        return copy.deepcopy(record["task"])


class AccountStoreLike:
    """Minimal stand-in for AccountStore's a2a_* internal row contract."""

    def __init__(self):
        self.rows = {}

    def a2a_create_task(self, user_id, text, context, result, artifacts=None):
        row = {
            "id": "task_acct_1",
            "user_id": user_id,
            "session_id": result.get("session_id"),
            "context_id": context.get("context_id") or context.get("contextId"),
            "state": "completed",
            "message": text,
            "result": {
                "reply": result.get("reply", ""),
                "session_id": result.get("session_id"),
                "artifacts": artifacts or result.get("artifacts") or [],
                "tool_events": result.get("tool_events") or [],
            },
            "created_at": 1700000000.0,
            "updated_at": 1700000000.5,
        }
        self.rows[row["id"]] = row
        return copy.deepcopy(row)

    def a2a_get_task(self, task_id, user_id):
        row = self.rows.get(task_id)
        if row is None or row["user_id"] != user_id:
            return None
        return copy.deepcopy(row)

    def a2a_cancel_task(self, task_id, user_id):
        row = self.rows.get(task_id)
        if row is None or row["user_id"] != user_id:
            return None
        if row["state"] in ("working", "submitted"):
            row["state"] = "canceled"
        return copy.deepcopy(row)


class A2ATests(unittest.TestCase):
    def setUp(self):
        self.service = FakeService()
        self.store = FakeTaskStore()
        self.user = {"id": 7, "email": "reader@example.org"}
        self.base_url = "https://agent.example/"

    def call(self, payload, **kwargs):
        return protocols.handle_a2a(
            payload,
            service=self.service,
            task_store=self.store,
            user=self.user,
            base_url=self.base_url,
            **kwargs,
        )

    def send(self, text="Find books on Hanafi fiqh", *, req_id=1, context_id="conv-1", parts=None):
        message = {
            "messageId": "msg-1",
            "role": "ROLE_USER",
            "parts": parts if parts is not None else [{"text": text}],
        }
        if context_id is not None:
            message["contextId"] = context_id
        return self.call(_rpc("SendMessage", {"message": message}, req_id=req_id))

    # ---- Agent Card ------------------------------------------------------
    def test_agent_card_v1_fields_and_security(self):
        card = protocols.a2a_agent_card("https://agent.example/")
        self.assertEqual(card["name"], protocols.A2A_AGENT_NAME)
        self.assertIn("description", card)
        self.assertEqual(card["url"], "https://agent.example/a2a")
        self.assertEqual(card["protocolVersion"], "1.0")
        self.assertEqual(card["version"], protocols.A2A_AGENT_VERSION)
        self.assertEqual(card["provider"]["organization"], "Al-Maktaba al-Basiqa")
        self.assertEqual(
            card["supportedInterfaces"],
            [
                {
                    "url": "https://agent.example/a2a",
                    "protocolBinding": "JSONRPC",
                    "protocolVersion": "1.0",
                }
            ],
        )
        self.assertIs(card["capabilities"]["streaming"], False)
        self.assertIs(card["capabilities"]["pushNotifications"], False)
        self.assertIs(card["capabilities"]["stateTransitionHistory"], False)
        self.assertEqual(card["defaultInputModes"], ["text/plain"])
        self.assertEqual(card["defaultOutputModes"], ["text/plain", "application/json"])

        skill_ids = {skill["id"] for skill in card["skills"]}
        self.assertIn("catalog-research", skill_ids)
        self.assertIn("collection-curation", skill_ids)
        for skill in card["skills"]:
            self.assertTrue(skill["name"])
            self.assertTrue(skill["description"])
            self.assertTrue(skill["tags"])
            self.assertTrue(skill["examples"])

        scheme = card["securitySchemes"]["bearerAuth"]
        self.assertEqual(scheme["httpAuthSecurityScheme"]["scheme"], "bearer")
        self.assertEqual(scheme["type"], "http")
        self.assertEqual(scheme["scheme"], "bearer")
        self.assertEqual(
            card["securityRequirements"],
            [{"schemes": {"bearerAuth": {"list": []}}}],
        )
        self.assertEqual(card["security"], [{"bearerAuth": []}])

    # ---- SendMessage / GetTask / CancelTask ------------------------------
    def test_send_message_creates_completed_task_with_reply_and_artifacts(self):
        response = self.send()
        self.assertEqual(response["jsonrpc"], "2.0")
        self.assertEqual(response["id"], 1)
        task = response["result"]["task"]
        self.assertTrue(task["id"])
        self.assertEqual(task["contextId"], "conv-1")
        self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")
        self.assertEqual(task["status"]["timestamp"], "2026-12-25T00:00:00.000Z")
        self.assertEqual(task["metadata"]["session_id"], "sess-1")
        self.assertEqual(
            task["metadata"]["tool_events"],
            [{"name": "search_catalog", "ok": True}],
        )

        by_name = {artifact["name"]: artifact for artifact in task["artifacts"]}
        self.assertEqual(set(by_name), {"reply", "Reading list"})
        reply_artifact = by_name["reply"]
        self.assertTrue(reply_artifact["artifactId"])
        self.assertEqual(
            reply_artifact["parts"],
            [{"text": "Found three books on Hanafi fiqh."}],
        )
        self.assertNotIn("kind", reply_artifact["parts"][0])

        pdf_artifact = by_name["Reading list"]
        self.assertEqual(pdf_artifact["artifactId"], "art_1")
        self.assertEqual(
            pdf_artifact["parts"],
            [
                {
                    "url": "https://agent.example/api/artifacts/art_1/content",
                    "filename": "reading-list.pdf",
                    "mediaType": "application/pdf",
                }
            ],
        )
        self.assertEqual(pdf_artifact["metadata"], {"kind": "pdf", "size": 1234})

        self.assertEqual(self.service.calls[0][0], "Find books on Hanafi fiqh")
        context = self.service.calls[0][1]
        self.assertEqual(context["user"], self.user)
        self.assertEqual(context["user_id"], 7)
        self.assertEqual(context["contextId"], "conv-1")
        self.assertEqual(context["messageId"], "msg-1")
        self.assertEqual(context["base_url"], "https://agent.example")

        self.assertEqual(len(self.store.create_calls), 1)
        call = self.store.create_calls[0]
        self.assertEqual(call["user_id"], 7)
        self.assertEqual(call["text"], "Find books on Hanafi fiqh")
        self.assertEqual(call["context"]["context_id"], "conv-1")
        self.assertEqual(call["result"]["reply"], "Found three books on Hanafi fiqh.")
        self.assertEqual(
            {artifact["name"] for artifact in call["artifacts"]},
            {"reply", "Reading list"},
        )

    def test_send_message_uses_session_id_when_no_context_id(self):
        response = self.send(context_id=None)
        task = response["result"]["task"]
        self.assertEqual(task["contextId"], "sess-1")
        self.assertEqual(self.service.calls[0][1]["contextId"], None)
        context = self.service.calls[0][1]
        self.assertIsNone(context["context_id"])
        self.assertEqual(self.store.create_calls[0]["context"]["context_id"], "sess-1")

    def test_send_message_accepts_legacy_part_shapes(self):
        response = self.send(
            parts=[{"kind": "text", "text": "Find prayer books"}],
        )
        self.assertEqual(
            response["result"]["task"]["metadata"]["session_id"],
            "sess-1",
        )
        self.assertEqual(self.service.calls[0][0], "Find prayer books")

        typed = self.send(
            parts=[{"type": "text", "text": "Part one"}, {"text": "Part two"}],
            req_id=2,
        )
        self.assertEqual(typed["id"], 2)
        self.assertEqual(self.service.calls[1][0], "Part one\nPart two")

    def test_send_message_normalizes_prebuilt_artifacts(self):
        self.service.result["artifacts"] = [
            {
                "artifactId": "prebuilt-1",
                "name": "Already A2A",
                "parts": [{"kind": "text", "text": "Attached note"}],
            },
            {
                "name": "Legacy Part",
                "parts": [{"type": "text", "text": "legacy kind"}],
            },
            {
                "id": "art_relative",
                "title": "Relative File",
                "filename": "note.pdf",
                "mime": "application/pdf",
                "url": "/api/artifacts/art_relative/content",
            },
        ]
        response = self.send()
        artifacts = response["result"]["task"]["artifacts"]
        by_name = {artifact["name"]: artifact for artifact in artifacts}
        self.assertEqual(by_name["Already A2A"]["artifactId"], "prebuilt-1")
        self.assertEqual(by_name["Already A2A"]["parts"], [{"text": "Attached note"}])
        self.assertEqual(by_name["Legacy Part"]["parts"], [{"text": "legacy kind"}])
        self.assertEqual(
            by_name["Relative File"]["parts"],
            [
                {
                    "url": "https://agent.example/api/artifacts/art_relative/content",
                    "filename": "note.pdf",
                    "mediaType": "application/pdf",
                }
            ],
        )

    def test_send_message_context_id_falls_back_to_session_or_uuid(self):
        self.service.result = {"reply": "Hello", "session_id": None}
        response = self.send(context_id=None)
        task = response["result"]["task"]
        self.assertTrue(task["contextId"])
        self.assertIsNone(self.service.calls[0][1]["context_id"])
        self.assertEqual(self.store.create_calls[0]["context"]["context_id"], task["contextId"])

    def test_get_task_returns_task_directly_and_enforces_owner(self):
        task_id = self.send()["result"]["task"]["id"]
        response = self.call(_rpc("GetTask", {"id": task_id}, req_id=2))
        task = response["result"]
        self.assertEqual(task["id"], task_id)
        self.assertNotIn("task", task)
        self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")

        other_user = protocols.handle_a2a(
            _rpc("GetTask", {"id": task_id}),
            service=self.service,
            task_store=self.store,
            user={"id": 99},
            base_url=self.base_url,
        )
        self.assertEqual(other_user["error"]["code"], -32001)

        missing = self.call(_rpc("GetTask", {"id": "nope"}, req_id=3))
        self.assertEqual(missing["error"]["code"], -32001)

    def test_cancel_task_working_canceled_and_errors(self):
        self.store.add_working_task(self.user["id"])

        canceled = self.call(_rpc("CancelTask", {"id": "task_working"}, req_id=1))
        self.assertEqual(canceled["result"]["id"], "task_working")
        self.assertEqual(canceled["result"]["status"]["state"], "TASK_STATE_CANCELED")

        fetched = self.call(_rpc("GetTask", {"id": "task_working"}, req_id=2))
        self.assertEqual(fetched["result"]["status"]["state"], "TASK_STATE_CANCELED")

        completed_id = self.send()["result"]["task"]["id"]
        not_cancelable = self.call(_rpc("CancelTask", {"id": completed_id}, req_id=3))
        self.assertEqual(not_cancelable["error"]["code"], -32002)

        missing = self.call(_rpc("CancelTask", {"id": "nope"}, req_id=4))
        self.assertEqual(missing["error"]["code"], -32001)

    def test_legacy_method_aliases(self):
        legacy = self.call(_rpc(
            "message/send",
            {
                "message": {
                    "messageId": "legacy-1",
                    "role": "user",
                    "parts": [{"kind": "text", "text": "Legacy message send"}],
                },
                "configuration": {"acceptedOutputModes": ["text/plain"]},
            },
            req_id=1,
        ))
        task_id = legacy["result"]["task"]["id"]
        self.assertEqual(self.service.calls[0][0], "Legacy message send")

        tasks_send = self.call(_rpc(
            "tasks/send",
            {
                "id": "old-task",
                "sessionId": "legacy-session",
                "message": {
                    "role": "user",
                    "parts": [{"type": "text", "text": "Legacy tasks send"}],
                },
            },
            req_id=2,
        ))
        self.assertEqual(tasks_send["result"]["task"]["contextId"], "legacy-session")
        self.assertEqual(self.service.calls[1][1]["taskId"], "old-task")

        direct = self.call(_rpc("tasks/get", {"id": task_id}, req_id=3))["result"]
        self.assertEqual(direct["id"], task_id)
        self.assertNotIn("task", direct)

        self.store.add_working_task(self.user["id"], task_id="legacy-cancel")
        canceled = self.call(_rpc("tasks/cancel", {"id": "legacy-cancel"}, req_id=4))["result"]
        self.assertEqual(canceled["status"]["state"], "TASK_STATE_CANCELED")

    def test_invalid_send_params(self):
        cases = [
            {},
            {"message": "not-an-object"},
            {"message": {"parts": []}},
            {"message": {"parts": ["not-an-object"]}},
            {"message": {"parts": [{"kind": "file", "text": "x"}]}},
            {"message": {"parts": [{"type": "image", "text": "x"}]}},
            {"message": {"parts": [{"text": 123}]}},
            {"message": {"parts": [{"text": "   "}]}},
            {"message": {"contextId": 42, "parts": [{"text": "hi"}]}},
            {"message": {"messageId": 42, "parts": [{"text": "hi"}]}},
            {"message": {"role": 42, "parts": [{"text": "hi"}]}},
        ]
        for index, params in enumerate(cases):
            with self.subTest(params=params):
                response = self.call(_rpc("SendMessage", params, req_id=index))
                self.assertEqual(response["error"]["code"], -32602)
        self.assertEqual(self.service.calls, [])

        bad_params = self.call(_rpc("SendMessage", ["not", "object"]))
        self.assertEqual(bad_params["error"]["code"], -32602)
        self.assertEqual(self.service.calls, [])

    def test_invalid_task_params(self):
        for method in ("GetTask", "CancelTask"):
            for params in ({}, {"id": ""}, {"id": 42}, {"taskId": ["x"]}):
                with self.subTest(method=method, params=params):
                    response = self.call(_rpc(method, params))
                    self.assertEqual(response["error"]["code"], -32602)

        response = self.call(_rpc("GetTask", {"taskId": "task_missing"}))
        self.assertEqual(response["error"]["code"], -32001)

    def test_streaming_is_rejected(self):
        for method in ("SendStreamingMessage", "message/stream", "tasks/sendSubscribe"):
            with self.subTest(method=method):
                response = self.call(_rpc(method, {"message": {"parts": [{"text": "hi"}]}}))
                self.assertEqual(response["error"]["code"], -32601)
                self.assertIn("streaming", response["error"]["message"])
        self.assertEqual(self.service.calls, [])

    def test_unknown_method_and_notifications(self):
        self.assertEqual(
            self.call(_rpc("ListTasks", {}))["error"]["code"],
            -32601,
        )
        self.assertIsNone(self.call({"jsonrpc": "2.0", "method": "SendMessage", "params": {}}))
        self.assertIsNone(self.call({"jsonrpc": "2.0", "method": "anything"}))

    def test_invalid_requests_and_parse_errors(self):
        self.assertEqual(self.call("not json")["error"]["code"], -32700)
        self.assertEqual(self.call(b"{bad")["error"]["code"], -32700)
        self.assertEqual(self.call(b"\xff")["error"]["code"], -32700)

        self.assertEqual(self.call({"jsonrpc": "1.0", "id": 1, "method": "GetTask"})["error"]["code"], -32600)
        self.assertEqual(self.call({"jsonrpc": "2.0", "id": 1})["error"]["code"], -32600)
        self.assertEqual(self.call({"jsonrpc": "2.0", "id": 1, "method": 5})["error"]["code"], -32600)
        self.assertEqual(self.call({"jsonrpc": "2.0", "id": {"x": 1}, "method": "GetTask"})["error"]["code"], -32600)
        self.assertEqual(self.call(42)["error"]["code"], -32600)
        self.assertEqual(self.call("[]")["error"]["code"], -32600)

    def test_internal_errors(self):
        self.service.error = RuntimeError("LLM unavailable")
        response = self.send()
        self.assertEqual(response["error"]["code"], -32603)
        self.assertIn("LLM unavailable", response["error"]["message"])
        self.assertEqual(self.store.create_calls, [])

        self.service.error = None
        self.service.result = None
        response = self.send()
        self.assertEqual(response["error"]["code"], -32603)

    def test_version_validation_when_supplied(self):
        rejected = self.call(
            _rpc("GetTask", {"id": "nope"}),
            a2a_version="0.3",
        )
        self.assertEqual(rejected["error"]["code"], -32009)
        self.assertEqual(rejected["error"]["data"]["supported"], ["1.0"])

        accepted = self.call(
            _rpc("GetTask", {"id": "nope"}),
            a2a_version="1.0",
        )
        self.assertEqual(accepted["error"]["code"], -32001)

    def test_batch_support(self):
        self.store.add_working_task(self.user["id"])
        responses = self.call([
            _rpc("GetTask", {"id": "task_working"}, req_id=1),
            {"jsonrpc": "2.0", "method": "SendMessage"},
            _rpc("CancelTask", {"id": "task_working"}, req_id=2),
        ])
        self.assertIsInstance(responses, list)
        self.assertEqual([item["id"] for item in responses], [1, 2])
        self.assertEqual(responses[0]["result"]["id"], "task_working")
        self.assertEqual(responses[1]["result"]["status"]["state"], "TASK_STATE_CANCELED")

        self.assertIsNone(self.call({"jsonrpc": "2.0", "method": "SendMessage"}))
        self.assertIsNone(self.call([
            {"jsonrpc": "2.0", "method": "SendMessage"},
            {"jsonrpc": "2.0", "method": "GetTask"},
        ]))

    def test_account_store_fallback_and_internal_state_normalization(self):
        store = AccountStoreLike()
        service = FakeService()
        response = protocols.handle_a2a(
            _rpc("SendMessage", {
                "message": {
                    "messageId": "m-account",
                    "role": "ROLE_USER",
                    "contextId": "conv-account",
                    "parts": [{"text": "Curate a collection"}],
                }
            }),
            service=service,
            task_store=store,
            user={"id": 7},
            base_url="https://agent.example",
        )
        task = response["result"]["task"]
        self.assertEqual(task["id"], "task_acct_1")
        self.assertEqual(task["contextId"], "conv-account")
        self.assertEqual(task["status"]["state"], "TASK_STATE_COMPLETED")
        self.assertEqual(task["status"]["timestamp"], "2023-11-14T22:13:20.500Z")
        self.assertEqual(task["metadata"]["session_id"], "sess-1")
        self.assertEqual(task["metadata"]["tool_events"], [{"name": "search_catalog", "ok": True}])
        self.assertEqual({artifact["name"] for artifact in task["artifacts"]}, {"reply", "Reading list"})

        fetched = protocols.handle_a2a(
            _rpc("GetTask", {"id": "task_acct_1"}),
            service=service,
            task_store=store,
            user={"id": 7},
            base_url="https://agent.example",
        )
        self.assertEqual(fetched["result"]["status"]["state"], "TASK_STATE_COMPLETED")
        self.assertEqual(fetched["result"]["artifacts"][0]["name"], "reply")

        denied = protocols.handle_a2a(
            _rpc("GetTask", {"id": "task_acct_1"}),
            service=service,
            task_store=store,
            user={"id": 8},
            base_url="https://agent.example",
        )
        self.assertEqual(denied["error"]["code"], -32001)


if __name__ == "__main__":
    unittest.main()
