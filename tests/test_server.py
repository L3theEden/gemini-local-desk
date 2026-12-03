import concurrent.futures
import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from localdesk.engine import Engine
from localdesk.server import DeskServer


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
        status, response = self.post("preview", {"text": f"工具请求\n```json\n{text}\n```"})
        self.assertEqual(status, 200, response)
        return {"id": response["id"]}

    def test_round_trip_and_simultaneous_approval(self):
        status, session = self.post("session", {})
        self.assertEqual(status, 200)
        self.assertIn("check", session["prompt"])
        request = self.preview("write", path="note.txt", content="你好\n")
        self.assertFalse((self.root / "note.txt").exists())
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            statuses = list(pool.map(lambda _: self.post("execute", request)[0], range(2)))
        self.assertEqual(sorted(statuses), [200, 409])
        self.assertEqual((self.root / "note.txt").read_text(encoding="utf8"), "你好\n")
        listing = self.post("execute", self.preview("list"))[1]["result"]
        self.assertIn({"type": "file", "name": "note.txt"}, listing["entries"])
        self.assertEqual(self.post("execute", self.preview("read", path="note.txt"))[1]["result"]["text"], "你好\n")
        result = self.post("execute", self.preview("run", task="check"))[1]["result"]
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
