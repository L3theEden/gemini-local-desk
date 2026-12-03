import json
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from localdesk.desktop import DesktopBridge
from localdesk.engine import Engine
from localdesk.server import DeskServer


class ChatDouble:
    def __init__(self):
        self.messages = queue.Queue()
        self.results = queue.Queue()
        self.closed = threading.Event()
        self.prompt = None
        self.fail_send = False

    def start(self, prompt):
        self.prompt = prompt

    def poll(self):
        try:
            return self.messages.get_nowait()
        except queue.Empty:
            return None

    def send(self, text):
        if self.fail_send:
            raise ValueError("聊天已经切换")
        self.results.put(json.loads(text)["result"])

    def stop(self):
        self.closed.set()

    def ask(self, tool, **args):
        self.messages.put(json.dumps({"tool": tool, "args": args}))


class DesktopBridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.server = DeskServer(Engine(self.root, {}), self.root, {})
        self.addCleanup(self.server.server_close)
        self.chat = ChatDouble()
        self.desktop = DesktopBridge(self.server, factory=lambda: self.chat, interval=0.005)
        self.addCleanup(self.desktop.close)
        with patch.object(sys, "platform", "darwin"):
            started = self.server.dispatch("/api/bridge/start", {"kind":"mac"})
        self.bridge = started["id"]

    def wait_for(self, predicate):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail("Desktop worker did not reach expected state")

    def status(self):
        return self.server.dispatch("/api/bridge/status", {"bridge":self.bridge})

    def test_native_session_auto_read_then_approval_and_ack(self):
        self.assertIn("Local Desk", self.chat.prompt)
        self.server.dispatch("/api/policy", {"mode":"read"})
        (self.root / "note.txt").write_text("sample", encoding="utf-8")
        # No action for prose, including a code example quoted as an explanation.
        self.chat.messages.put('例如\n```json\n{"tool":"list","args":{}}\n```')
        self.chat.ask("read", path="note.txt")
        self.assertEqual(self.chat.results.get(timeout=4)["text"], "sample")
        self.chat.ask("write", path="note.txt", content="changed")
        self.wait_for(lambda: self.status().get("preview"))
        self.assertEqual((self.root / "note.txt").read_text(), "sample")
        self.server.dispatch("/api/execute", {"id":self.status()["preview"]["id"]})
        self.assertEqual(self.chat.results.get(timeout=4)["bytes_written"], 7)
        self.wait_for(lambda: self.status()["state"] == "idle")
        self.assertEqual((self.root / "note.txt").read_text(), "changed")
        self.server.dispatch("/api/bridge/stop", {"bridge":self.bridge})
        self.assertTrue(self.chat.closed.wait(4))

    def test_uncertain_native_send_stops_without_reexecuting(self):
        self.server.dispatch("/api/policy", {"mode":"all"})
        self.chat.fail_send = True
        self.chat.ask("write", path="note.txt", content="once")
        self.assertTrue(self.chat.closed.wait(4))
        overview = self.server.dispatch("/api/overview", {})
        self.assertIsNone(overview["bridge"])
        self.assertEqual(overview["bridge_error"], "聊天已经切换")
        self.assertEqual((self.root / "note.txt").read_text(), "once")
