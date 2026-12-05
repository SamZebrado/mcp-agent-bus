from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable

from . import __version__
from .bus import AgentBus, BusError


def schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required or []}


TOOLS: dict[str, dict[str, Any]] = {
    "register_agent": schema(
        {"agent_name": {"type": "string"}, "role": {"type": "string"}},
        ["agent_name"],
    ),
    "send_task": schema(
        {
            "to": {"type": "string"},
            "body": {"type": "string"},
            "acceptance_criteria": {},
            "priority": {"type": "integer"},
            "timeout_s": {"type": "integer"},
            "from_agent": {"type": "string"},
            "client_request_id": {"type": "string"},
        },
        ["to", "body"],
    ),
    "wait_for_task": schema(
        {
            "agent_name": {"type": "string"},
            "max_wait_s": {"type": "integer"},
            "lease_s": {"type": "integer"},
        },
        ["agent_name"],
    ),
    "poll_for_task": schema(
        {
            "agent_name": {"type": "string"},
            "lease_s": {"type": "integer"},
        },
        ["agent_name"],
    ),
    "claim_task": schema(
        {"task_id": {"type": "string"}, "agent_name": {"type": "string"}, "lease_s": {"type": "integer"}},
        ["task_id", "agent_name"],
    ),
    "append_progress": schema(
        {"task_id": {"type": "string"}, "agent_name": {"type": "string"}, "message": {"type": "string"}, "evidence": {}},
        ["task_id", "agent_name", "message"],
    ),
    "finish_task": schema(
        {
            "task_id": {"type": "string"},
            "agent_name": {"type": "string"},
            "status": {"type": "string", "enum": ["blocked", "done", "failed", "rejected", "cancelled", "expired"]},
            "summary": {"type": "string"},
            "changed_files": {},
            "evidence": {},
            "error_message": {"type": "string"},
        },
        ["task_id", "agent_name", "status", "summary"],
    ),
    "wait_for_result": schema(
        {"task_id": {"type": "string"}, "max_wait_s": {"type": "integer"}},
        ["task_id"],
    ),
    "poll_for_result": schema(
        {"task_id": {"type": "string"}},
        ["task_id"],
    ),
    "get_task": schema({"task_id": {"type": "string"}}, ["task_id"]),
    "list_tasks": schema({"filter": {"type": "object"}}, []),
    "codex_bus_sync": schema(
        {
            "agent_name": {"type": "string"},
            "role": {"type": "string"},
            "send": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "to": {"type": "string"},
                        "body": {"type": "string"},
                        "acceptance_criteria": {},
                        "priority": {"type": "integer"},
                        "timeout_s": {"type": "integer"},
                        "from_agent": {"type": "string"},
                        "client_request_id": {"type": "string"},
                    },
                    "required": ["to", "body"],
                },
            },
            "claim": {
                "type": "object",
                "properties": {
                    "enabled": {"type": "boolean"},
                    "lease_s": {"type": "integer"},
                    "limit": {"type": "integer"},
                },
            },
            "finish": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "task_id": {"type": "string"},
                        "agent_name": {"type": "string"},
                        "status": {
                            "type": "string",
                            "enum": ["blocked", "done", "failed", "rejected", "cancelled", "expired"],
                        },
                        "summary": {"type": "string"},
                        "changed_files": {},
                        "evidence": {},
                        "error_message": {"type": "string"},
                    },
                    "required": ["task_id", "status", "summary"],
                },
            },
            "watch": {"type": "array", "items": {"type": "string"}},
            "list": {"type": "object"},
            "compact": {"type": "boolean"},
        },
        ["agent_name"],
    ),
    "cleanup_event_log": schema(
        {
            "keep_last_lines": {"type": "integer"},
            "archive": {"type": "boolean"},
            "min_bytes": {"type": "integer"},
        },
        [],
    ),
    "cancel_task": schema(
        {
            "task_id": {"type": "string"},
            "agent_name": {"type": "string"},
            "reason": {"type": "string"},
        },
        ["task_id", "agent_name"],
    ),
    "accept_task_result": schema(
        {
            "task_id": {"type": "string"},
            "agent_name": {"type": "string"},
            "note": {"type": "string"},
        },
        ["task_id", "agent_name"],
    ),
    "reject_task_result": schema(
        {
            "task_id": {"type": "string"},
            "agent_name": {"type": "string"},
            "note": {"type": "string"},
        },
        ["task_id", "agent_name"],
    ),
    "doctor": schema(
        {
            "recent_limit": {"type": "integer"},
            "stranded_after_s": {"type": "integer"},
        },
        [],
    ),
}

# Provider-neutral compact sync name. Keep the original Codex-specific name as a
# backward-compatible alias for existing configurations.
TOOLS["bus_sync"] = TOOLS["codex_bus_sync"]


class McpServer:
    def __init__(self, data_dir: Path | None = None):
        self.bus = AgentBus(data_dir)

    def close(self) -> None:
        self.bus.close()

    def handle(self, request: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(request, dict):
            return self.error(None, -32600, "invalid request: expected an object")
        method = request.get("method")
        req_id = request.get("id")
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "mcp-agent-bus", "version": __version__},
                    "instructions": (
                        "Prefer bus_sync for the common register/send/claim/finish/watch/list flow. "
                        "codex_bus_sync is retained as a backward-compatible alias. Avoid manual polling loops and avoid "
                        "frequent append_progress unless a durable human-auditable checkpoint is truly needed."
                    ),
                }
                return {"jsonrpc": "2.0", "id": req_id, "result": result}
            if method == "notifications/initialized":
                return None
            if method == "ping":
                if "id" not in request:
                    return None
                return {"jsonrpc": "2.0", "id": req_id, "result": {}}
            if method == "tools/list":
                tools = [
                    {
                        "name": name,
                        "description": tool_description(name),
                        "inputSchema": input_schema,
                    }
                    for name, input_schema in TOOLS.items()
                ]
                return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}
            if method == "tools/call":
                params = request.get("params") or {}
                name = params.get("name")
                arguments = params.get("arguments") or {}
                result = self.call_tool(name, arguments)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, sort_keys=True)}],
                        "isError": False,
                    },
                }
            return self.error(req_id, -32601, f"method not found: {method}")
        except BusError as exc:
            return self.error(req_id, -32000, str(exc))
        except Exception:
            # Hosts may retain stdio responses. Do not send unexpected exception
            # messages or stack frames: they can include local paths or input.
            return self.error(req_id, -32000, "internal bus error")

    def error(self, req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        if name not in TOOLS:
            raise BusError(f"unknown tool: {name}")
        implementation_name = "codex_bus_sync" if name == "bus_sync" else name
        func: Callable[..., Any] = getattr(self.bus, implementation_name)
        return func(**arguments)


def tool_description(name: str) -> str:
    descriptions = {
        "register_agent": "Register or refresh a local agent identity.",
        "send_task": "Create a delegated task for another agent.",
        "wait_for_task": "Bounded wait for the next task for an agent, then claim it with a lease.",
        "poll_for_task": "Non-blocking check for the next task for an agent; claim it if available.",
        "claim_task": "Claim a specific new or expired task.",
        "append_progress": "Append auditable progress and mark claimed tasks running.",
        "finish_task": "Finish or block a claimed task with summary and evidence.",
        "wait_for_result": "Bounded wait for a task to reach a terminal result.",
        "poll_for_result": "Non-blocking check for a task's result; return immediately.",
        "get_task": "Read a task including progress entries.",
        "list_tasks": "List tasks with optional status/to/limit filter.",
        "bus_sync": (
            "Provider-neutral compact mode: auto-register an agent and combine send, claim, finish, watch, and list into one call."
        ),
        "codex_bus_sync": (
            "Backward-compatible alias for bus_sync. Existing Codex configurations may keep using this name."
        ),
        "cleanup_event_log": "Archive old event-log lines and keep only the newest tail in events.jsonl.",
        "cancel_task": "Cancel a new or expired task as its original sender.",
        "accept_task_result": "Accept a done result as its original planner without changing done status.",
        "reject_task_result": "Reject a done result as its original planner without changing done status.",
        "doctor": "Inspect paths, SQLite, events, leases, agents, stranded tasks, and possible duplicates.",
    }
    return descriptions[name]


def main() -> int:
    server = McpServer()
    try:
        # MCP defines UTF-8 frames, independent of the locale or PYTHONIOENCODING.
        stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
        for line in stdin:
            if not line.strip():
                continue
            try:
                request = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                response = server.error(None, -32700, "parse error")
            else:
                response = server.handle(request)
            if response is not None:
                stdout.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
                stdout.flush()
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
