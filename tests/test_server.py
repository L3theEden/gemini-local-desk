import concurrent.futures
import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from localdesk.engine import Engine, legacy_task_command
from localdesk.server import DeskHandler, DeskServer


class DeskStartupBurstTests(unittest.TestCase):
    def test_initial_browser_connections_survive_before_accept_loop_starts(self):
        # Stage an entire first-page burst while no Python worker can accept
        # it. A small listen backlog loses later assets even on loopback.
        routes = ("/", "/style.css", "/app.js", "/chat.js", "/questions.js", "/pairing.js", "/stream.js",
                  "/brand.png", "/brand.png", "/style.css", "/app.js", "/chat.js", "/brand.png")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            server = DeskServer(Engine(root), root)
            connections = []
            thread = None
            try:
                for number, route in enumerate(routes, 1):
                    connection = http.client.HTTPConnection(server.authority, timeout=2)
                    connections.append(connection)
                    try:
                        connection.connect()
                    except OSError as error:
                        self.fail("First-page connection %d was lost before serving: %s" %
                                  (number, type(error).__name__))

                thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
                thread.start()
                for route, connection in zip(routes, connections):
                    with self.subTest(resource=route):
                        connection.request("GET", route)
                        response = connection.getresponse()
                        expected, mime = server.assets[route]
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.getheader("Content-Type"), mime)
                        self.assertEqual(response.getheader("Content-Length"), str(len(expected)))
                        self.assertEqual(response.read(), expected)
            finally:
                for connection in connections:
                    connection.close()
                if thread is not None:
                    server.shutdown()
                    thread.join(timeout=5)
                server.server_close()


class DeskIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        tasks = {"check": [sys.executable, "-I", "-c", "print('desk ok')"]}
        self.server = DeskServer(Engine(self.root, tasks), self.root, tasks)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()
        self.directory.cleanup()

    def post(self, action, body, **overrides):
        conn = http.client.HTTPConnection(self.server.authority, timeout=10)
        headers = {"Origin": self.server.origin, "Content-Type": "application/json",
                   "X-Desk-Token": self.server.token, **overrides}
        try:
            conn.request("POST", "/api/" + action, body=json.dumps(body), headers=headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def preview(self, tool, **kwargs):
        text = json.dumps({"tool": tool, "args": kwargs})
        pasted = text if tool == "command" else f"工具请求\n```json\n{text}\n```"
        status, response = self.post("preview", {"text": pasted})
        self.assertEqual(status, 200, response)
        return {"id": response["id"]}

    def test_round_trip_and_simultaneous_approval(self):
        status, session = self.post("session", {})
        self.assertEqual(status, 200)
        self.assertIn('"tool":"tool_help"', session["prompt"])
        self.assertNotIn("check", session["prompt"])
        status, help_result = self.post("preview", {"text": '{"tool":"tool_help","args":{"tool":"command"}}'})
        self.assertEqual(status, 200)
        self.assertEqual(help_result["result"]["name"], "command")
        self.assertNotIn(sys.executable, json.dumps(help_result))
        request = self.preview("write", path="note.txt", content="你好\n")
        self.assertFalse((self.root / "note.txt").exists())
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            statuses = list(pool.map(lambda _: self.post("execute", request)[0], range(2)))
        self.assertEqual(sorted(statuses), [200, 409])
        self.assertEqual((self.root / "note.txt").read_text(encoding="utf8"), "你好\n")
        listing = self.post("execute", self.preview("list"))[1]["result"]
        self.assertIn({"type": "file", "name": "note.txt"}, listing["entries"])
        self.assertEqual(self.post("execute", self.preview("read", path="note.txt"))[1]["result"]["text"], "你好\n")
        result = self.post("execute", self.preview("command", command=legacy_task_command(self.server.engine.tasks["check"])))[1]["result"]
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["output"].strip(), "desk ok")

    def test_cancel_expiry_and_changed_file(self):
        request = self.preview("write", path="a", content="a")
        self.assertEqual(self.post("cancel", request)[0], 200)
        self.assertEqual(self.post("execute", request)[0], 409)
        self.assertFalse((self.root / "a").exists())
        (self.root / "a").write_text("first")
        request = self.preview("write", path="a", content="wanted")
        (self.root / "a").write_text("someone else saved")
        self.assertEqual(self.post("execute", request)[0], 400)
        self.assertEqual((self.root / "a").read_text(), "someone else saved")
        self.server.ttl = 0
        self.assertEqual(self.post("execute", self.preview("list"))[0], 409)

    def test_request_boundary(self):
        for override in ({"Host": "another-host"}, {"Origin": "https://gemini.google.com"},
                         {"X-Desk-Token": ""}, {"Origin": "null"}):
            self.assertEqual(self.post("session", {}, **override)[0], 403)
        self.assertEqual(self.post("session", {}, **{"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.post("execute", {"tool": "run", "args": {"task": "check"}})[0], 400)
        for source in ('{"tool":"list","tool":"run","args":{}}',
                       '{"tool":"run","args":{"task":"unconfigured"}}', "[]",
                       '```json\n{}\n```\n```json\n{}\n```'):
            self.assertEqual(self.post("preview", {"text": source})[0], 400)

    def test_diagnostics_export_reports_recent_faults_without_session_data(self):
        path = "do-not-export-private-path.txt"
        prompt = "do-not-export-private-prompt"
        note = "do-not-export-private-file-content"
        (self.root / path).write_text(note, encoding="utf-8")
        command = "echo do-not-export-private-command"
        status, preview = self.post("preview", {"text": "LOCALDESK_COMMAND_V1\n{}\n" + command})
        self.assertEqual(status, 200, preview)
        self.assertEqual(self.post("execute", {"id": preview["id"]})[0], 200)
        opening = self.post("bridge/start", {"kind": "web", "question": prompt})[1]
        key = opening["id"]
        malformed = '{"tool":"read","args":{"path":"' + path + '",}}'
        self.assertEqual(self.post("bridge/request", {"bridge": key, "id": "private-message-id", "text": malformed})[0], 200)
        self.assertEqual(self.post("bridge/status", {"bridge": "wrong-bridge"})[0], 409)
        self.assertEqual(self.post("diagnostics/event", {"code": "web_receipt_timeout"})[0], 200)
        self.assertEqual(self.post("diagnostics/event", {"code": prompt})[0], 400)
        self.assertEqual(self.post("bridge/stop", {"bridge": key, "reason": prompt})[0], 200)
        browser = {"source": "workbench", "code": "api_network_error", "operation": "bridge/status", "age_ms": 900}
        status, report = self.post("diagnostics/export", {"events": [browser]})
        self.assertEqual(status, 200, report)
        self.assertEqual(report["scope"], "session")
        self.assertEqual((report["summary"]["bridge"], report["summary"]["state"]), ("web", "error"))
        self.assertEqual(report["browser_events"], [browser])
        self.assertTrue({"started", "bridge_started", "bridge_failed", "executed", "format_error", "request_failed",
                         "web_receipt_timeout"}.issubset(e["code"] for e in report["events"]))
        serialized = json.dumps(report)
        for secret in (prompt, path, note, "do-not-export-private-command", key, self.server.token, str(self.root),
                       "private-message-id", "wrong-bridge"):
            self.assertNotIn(secret, serialized)

    def test_export_is_authenticated_and_works_without_bridge_or_work_lock(self):
        for overrides in ({"X-Desk-Token": ""}, {"Origin": "https://gemini.google.com"}, {"Host": "remote"}):
            self.assertEqual(self.post("diagnostics/export", {}, **overrides)[0], 403)
            self.assertEqual(self.post("diagnostics/event", {"code": "web_started"}, **overrides)[0], 403)
        self.assertEqual(self.post("diagnostics/export", {"events": [{"text": "private"}]})[0], 400)
        self.assertEqual(self.post("diagnostics/export", {"events": "a" * (16 * 1024)})[0], 413)
        self.assertEqual(self.post("diagnostics/export", {"events": ["x" * 16384]})[0], 413)
        with self.server.work_lock:
            with patch.object(self.server.engine, "preview", side_effect=AssertionError("must not access project")):
                status, report = self.post("diagnostics/export", {})
        self.assertEqual(status, 200, report)
        self.assertIsNone(report["summary"])
        status, report = self.post("diagnostics/export", {})
        self.assertEqual(status, 200)
        self.assertEqual(report["summary"]["state"], "disconnected")
        self.assertEqual([event["code"] for event in report["events"]], ["started"])

    def test_unexpected_fault_has_a_safe_error_category(self):
        with patch.object(self.server.engine, "preview", side_effect=TypeError("private object contents")):
            status, result = self.post("preview", {"text": '{"tool":"list","args":{}}'})
        self.assertEqual(status, 500)
        report = self.post("diagnostics/export", {})[1]
        event = report["events"][-1]
        self.assertEqual((event["operation"], event["code"], event["status"], event["category"]),
                         ("preview", "internal_error", 500, "type_error"))
        self.assertNotIn("private object contents", json.dumps([report, result]))

    def test_launch_url_redirects_once_without_exposing_token_in_query(self):
        url = self.server.launch_url()
        self.assertNotIn(self.server.token, url)
        path = url.removeprefix(self.server.origin)
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        conn.request("GET", path, headers={"Host": self.server.authority})
        first = conn.getresponse()
        first.read()
        self.assertEqual(first.status, 302)
        self.assertEqual(first.getheader("Location"), f"/#{self.server.token}")
        conn.close()
        # Replaying the single-use launch code must fail.
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        conn.request("GET", path, headers={"Host": self.server.authority})
        replay = conn.getresponse()
        replay.read()
        self.assertEqual(replay.status, 403)
        conn.close()

    def test_events_stream_requires_token_and_pushes_state_mutations(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        conn.request("GET", "/api/events", headers={"Host": self.server.authority})
        unauth = conn.getresponse()
        unauth.read()
        self.assertEqual(unauth.status, 403)
        conn.close()

        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        conn.request("GET", "/api/events", headers={"Host": self.server.authority, "X-Desk-Token": self.server.token})
        stream = conn.getresponse()
        self.assertEqual(stream.status, 200)
        self.assertIn("text/event-stream", stream.getheader("Content-Type", ""))
        first = stream.readline().decode("utf-8")
        stream.readline()  # blank event separator
        self.assertTrue(first.startswith("data: "))
        first_seq = json.loads(first[6:])["seq"]
        status, _ = self.post("policy", {"mode": "read"})
        self.assertEqual(status, 200)
        second = stream.readline().decode("utf-8")
        stream.readline()
        self.assertTrue(second.startswith("data: "))
        self.assertGreater(json.loads(second[6:])["seq"], first_seq)
        # fail_bridge also pushes an SSE update even though it bypasses dispatch().
        opened = self.post("bridge/start", {"kind": "web"})[1]
        stream.readline()
        stream.readline()
        self.server.fail_bridge(opened["id"], "合成中断")
        third = stream.readline().decode("utf-8")
        stream.readline()
        self.assertTrue(third.startswith("data: "))
        conn.close()
        # Cross-origin SSE requests are rejected.
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        conn.request("GET", "/api/events", headers={
            "Host": self.server.authority, "Origin": "https://evil.example", "X-Desk-Token": self.server.token
        })
        cross = conn.getresponse()
        cross.read()
        self.assertEqual(cross.status, 403)
        conn.close()

    def test_events_stream_releases_client_slot_when_handshake_disconnects(self):
        # A browser may abort fetch before the response headers reach it. Such
        # disconnects must not permanently consume all sixteen event slots.
        headers = {"Host": self.server.authority, "X-Desk-Token": self.server.token}
        with patch.object(DeskHandler, "end_headers", side_effect=BrokenPipeError):
            for _ in range(self.server._max_sse_clients + 1):
                conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
                try:
                    conn.request("GET", "/api/events", headers=headers)
                    with self.assertRaises(http.client.RemoteDisconnected):
                        conn.getresponse()
                finally:
                    conn.close()
                self.assertEqual(self.server._sse_clients, 0)
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            conn.request("GET", "/api/events", headers=headers)
            stream = conn.getresponse()
            self.assertEqual(stream.status, 200)
            self.assertTrue(stream.readline().startswith(b"data: "))
        finally:
            conn.close()

    def test_preview_always_review_blocks_silent_mutation_and_routes_match_frontend(self):
        self.post("policy", {"mode": "write"})
        status, ticket = self.post("preview", {
            "text": json.dumps({"tool": "write", "args": {"path": "guarded.txt", "content": "x"}}),
            "always_review": True,
        })
        self.assertEqual(status, 200, ticket)
        self.assertIn("id", ticket)
        self.assertFalse((self.root / "guarded.txt").exists())
        self.assertEqual(self.post("preview", {"text": "{}", "always_review": "yes"})[0], 400)
        # Single-source parity: frontend apiOperations must stay aligned with routes.OPERATIONS.
        import re
        from localdesk.routes import OPERATIONS
        app_js = (Path(__file__).resolve().parents[1] / "localdesk" / "static" / "app.js").read_text(encoding="utf-8")
        block = re.search(r"const apiOperations = new Set\(\[(.*?)\]\);", app_js, re.S)
        self.assertIsNotNone(block)
        frontend_ops = set(re.findall(r'"([^"]+)"', block.group(1)))
        self.assertEqual(frontend_ops, set(OPERATIONS))
        # Expired launch URL cannot be redeemed.
        expired_url = self.server.launch_url(ttl=-1)
        path = expired_url.removeprefix(self.server.origin)
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        conn.request("GET", path, headers={"Host": self.server.authority})
        res = conn.getresponse()
        res.read()
        self.assertEqual(res.status, 403)
        conn.close()
