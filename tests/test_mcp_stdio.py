from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp_agent_bus.server import McpServer


class McpStdioTests(unittest.TestCase):
    def test_malformed_frames_do_not_terminate_server(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["MCP_AGENT_BUS_DATA_DIR"] = tmp
            frames = ['{bad', 'null', '[]', '42', '"text"']
            frames.append(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/list"}))
            result = subprocess.run(
                [sys.executable, "-m", "mcp_agent_bus.server"],
                input="\n".join(frames) + "\n", capture_output=True,
                text=True, env=env, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            replies = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual(len(replies), len(frames))
            self.assertEqual(replies[0]["error"]["code"], -32700)
            for reply in replies[1:-1]:
                self.assertEqual(reply["error"]["code"], -32600)
                self.assertIsNone(reply["id"])
            self.assertEqual(replies[-1]["id"], 7)
            self.assertIn("tools", replies[-1]["result"])
            self.assertEqual(result.stderr, "")

    def test_ping_preserves_request_id_and_keeps_transport_alive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["MCP_AGENT_BUS_DATA_DIR"] = tmp
            frames = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": "liveness", "method": "ping"},
                {"jsonrpc": "2.0", "id": 0, "method": "ping"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            ]
            result = subprocess.run(
                [sys.executable, "-m", "mcp_agent_bus.server"],
                input="\n".join(map(json.dumps, frames)) + "\n",
                capture_output=True, text=True, env=env, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")
            replies = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual([reply["id"] for reply in replies], [1, "liveness", 0, 2])
            self.assertEqual(replies[1], {"jsonrpc": "2.0", "id": "liveness", "result": {}})
            self.assertEqual(replies[2], {"jsonrpc": "2.0", "id": 0, "result": {}})
            self.assertIn("tools", replies[3]["result"])

    def test_utf8_round_trip_ignores_local_stdio_encoding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["MCP_AGENT_BUS_DATA_DIR"] = tmp
            # Simulate a host running Python with a non-UTF-8 pipe encoding.
            env["PYTHONIOENCODING"] = "ascii"
            frame = {
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {
                    "name": "register_agent",
                    "arguments": {"agent_name": "审阅者", "role": "確認係"},
                },
            }
            ping = {"jsonrpc": "2.0", "id": 2, "method": "ping"}
            result = subprocess.run(
                [sys.executable, "-m", "mcp_agent_bus.server"],
                input=b"\n".join((json.dumps(frame, ensure_ascii=False).encode("utf-8"),
                                   json.dumps(ping).encode("ascii"), b"")),
                capture_output=True, env=env, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, b"")
            replies = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual([reply["id"] for reply in replies], [1, 2])
            payload = json.loads(replies[0]["result"]["content"][0]["text"])
            self.assertEqual(payload["agent_name"], "审阅者")
            self.assertEqual(payload["role"], "確認係")
            self.assertEqual(replies[1]["result"], {})

    def test_internal_failures_do_not_return_exception_details(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            server = McpServer(Path(tmp))
            try:
                request = {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                           "params": {"name": "list_tasks", "arguments": {}}}
                with patch.object(server, "call_tool", side_effect=RuntimeError("private diagnostic")):
                    self.assertEqual(server.handle(request), {
                        "jsonrpc": "2.0", "id": 7,
                        "error": {"code": -32000, "message": "internal bus error"},
                    })
                self.assertFalse(server.handle(request)["result"]["isError"])
            finally:
                server.close()

    def test_tools_list_and_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["MCP_AGENT_BUS_DATA_DIR"] = tmp
            proc = subprocess.Popen(
                [sys.executable, "-m", "mcp_agent_bus.server"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            assert proc.stdin is not None
            assert proc.stdout is not None
            try:
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}) + "\n")
                proc.stdin.flush()
                init = json.loads(proc.stdout.readline())
                self.assertEqual(init["result"]["serverInfo"]["name"], "mcp-agent-bus")
                self.assertIn("bus_sync", init["result"]["instructions"])

                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
                proc.stdin.flush()
                listed = json.loads(proc.stdout.readline())
                names = {tool["name"] for tool in listed["result"]["tools"]}
                self.assertIn("send_task", names)
                self.assertIn("wait_for_result", names)
                self.assertIn("bus_sync", names)
                self.assertIn("codex_bus_sync", names)
                self.assertIn("doctor", names)
                self.assertIn("cancel_task", names)
                self.assertIn("accept_task_result", names)

                call = {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "register_agent", "arguments": {"agent_name": "worker"}},
                }
                proc.stdin.write(json.dumps(call) + "\n")
                proc.stdin.flush()
                result = json.loads(proc.stdout.readline())
                payload = json.loads(result["result"]["content"][0]["text"])
                self.assertEqual(payload["agent_name"], "worker")

                sync = {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "codex_bus_sync",
                        "arguments": {
                            "agent_name": "planner",
                            "send": [{
                                "to": "worker",
                                "body": "compact task",
                                "client_request_id": "compact-1",
                            }],
                        },
                    },
                }
                proc.stdin.write(json.dumps(sync) + "\n")
                proc.stdin.flush()
                sync_result = json.loads(proc.stdout.readline())
                sync_payload = json.loads(sync_result["result"]["content"][0]["text"])
                self.assertTrue(sync_payload["compact"])
                self.assertEqual(sync_payload["send"][0]["status"], "new")

                doctor = {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "doctor", "arguments": {}},
                }
                proc.stdin.write(json.dumps(doctor) + "\n")
                proc.stdin.flush()
                doctor_result = json.loads(proc.stdout.readline())
                doctor_payload = json.loads(doctor_result["result"]["content"][0]["text"])
                self.assertEqual(doctor_payload["status"], "PASS")
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                if proc.stdin:
                    proc.stdin.close()
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
