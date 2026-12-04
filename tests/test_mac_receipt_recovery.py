import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from localdesk.desktop import DesktopBridge
from localdesk.engine import Engine
from localdesk.mac_chat import MacChat
from localdesk.server import DeskServer
if __package__:
    from .test_mac_chat import ChatWindow, Node, code_response
else:
    from test_mac_chat import ChatWindow, Node, code_response


class RedrawnChat(MacChat):
    """Project one incomplete native sample, then restore the exact original AX rows."""
    settle_seconds = 0.005

    def __init__(self, window, stage, projection):
        super().__init__()
        self.fixture = window
        self.stage = stage
        self.projection = projection
        self.phase = None
        self.third_row = None
        self.sampled = False
        self.receipts = []
        self.verifications = 0

    def poll(self):
        self.phase = "poll"
        try:
            return super().poll()
        finally:
            self.phase = None

    def check_tool_turn(self):
        self.phase = "check"
        try:
            result = super().check_tool_turn()
            if self.third_row in self.fixture.rows.children:
                self.verifications += 1
            return result
        finally:
            self.phase = None

    def _view(self, **kwargs):
        if self.third_row not in self.fixture.rows.children or self.phase != self.stage or self.sampled:
            return super()._view(**kwargs)
        self.sampled = True
        rows = self.fixture.rows.children
        original = rows.copy()
        if self.projection == "missing":
            rows.remove(self.receipts[0][0])
        else:
            row, text = self.receipts[1]
            cropped = Node("AXHeading", AXDescription=text[:192] + "…")
            rows[rows.index(row)] = Node("AXRow", Node("AXCell", cropped))
        try:
            return super()._view(**kwargs)
        finally:
            rows[:] = original


@unittest.skipUnless(shutil.which("git"), "requires git for synthetic git-show output")
class MacReceiptRecoveryTests(unittest.TestCase):
    def test_unchanged_receipts_control(self):
        self._run_journeys([("control", "unchanged")])

    def test_two_delivered_git_results_before_gradle_approval(self):
        self._run_journeys((stage, change) for stage in ("poll", "check") for change in ("missing", "cropped"))

    def _run_journeys(self, cases):
        for stage, change in cases:
            with self.subTest(stage=stage, change=change), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                paths = ["first.txt", "second.txt"]
                subprocess.run(["git", "init", "--quiet", "--template=", "."], cwd=root, check=True)
                for name in paths:
                    (root / name).write_bytes("".join(f"{name} synthetic revision contents {i:04d}\n"
                                                       for i in range(320)).encode())
                subprocess.run(["git", "-c", "core.hooksPath=disabled-hooks", "add", "--", *paths],
                               cwd=root, capture_output=True, check=True)
                window = ChatWindow()
                native = RedrawnChat(window, stage, change)
                with DeskServer(Engine(root, {}), root, {}) as desk:
                    desktop = DesktopBridge(desk, factory=lambda: native, interval=0.005)
                    def cards():
                        return [m for m in desk.dispatch("/api/chat/history", {})["messages"] if m["role"] == "tool"]
                    def until(get):
                        deadline = time.monotonic() + 6
                        while time.monotonic() < deadline:
                            error = desk.dispatch("/api/overview", {})["bridge_error"]
                            if error:
                                self.fail(f"{stage}: {error}; deliveries={[c.get('delivery') for c in cards()]}")
                            value = get()
                            if value:
                                return value
                            time.sleep(0.005)
                        self.fail(f"{stage}: timed out; redraw sampled={native.sampled}, cards={len(cards())}")
                    def command(text):
                        return code_response(json.dumps({"tool": "command", "args": {"command": text, "cwd": "."}}))
                    try:
                        with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api):
                            key = desk.dispatch("/api/bridge/start", {"kind": "mac", "question": "逐次核对项目中的合成改动"})["id"]
                        desk.dispatch("/api/policy", {"mode": "all"})
                        def pending():
                            return desk.dispatch("/api/bridge/status", {"bridge": key}).get("preview")
                        pane = window.editor.get("AXParent").get("AXParent")
                        post = next(n for n in pane.children if n.text("AXIdentifier") == "send_button")
                        original_post = post.press
                        def post_receipt():
                            wire = window.editor.text("AXValue")
                            original_post()
                            native.receipts.append((window.rows.children[-1], wire))
                        post.press = Mock(side_effect=post_receipt)
                        for i, name in enumerate(paths, 1):
                            cmd = "git show :" + name
                            window.rows.children.append(command(cmd))
                            ticket = until(pending)
                            self.assertTrue(ticket["detail"].endswith(cmd))
                            result = desk.dispatch("/api/execute", {"id": ticket["id"]})["result"]
                            self.assertEqual(result["exit_code"], 0)
                            self.assertGreater(len(result["output"]), 8000)
                            self.assertIn(f"{name} synthetic revision contents 0319", result["output"])
                            until(lambda: len(cards()) == i and cards()[-1].get("delivery") == "delivered")
                            self.assertEqual(json.loads(native.receipts[-1][1])["result"], result)

                        self.assertNotEqual(native.receipts[0][1], native.receipts[1][1])
                        gradle = "./gradlew :app:testDebugUnitTest"
                        native.third_row = command(gradle)
                        window.rows.children.append(native.third_row)
                        third = until(pending)
                        self.assertEqual(native.sampled, stage != "control")
                        self.assertTrue(third["detail"].endswith(gradle))
                        until(lambda: native.verifications >= 3)
                        self.assertEqual(pending()["id"], third["id"])
                        self.assertEqual([(c["tool"], c["state"], c.get("delivery")) for c in cards()],
                                         [("command", "executed", "delivered"), ("command", "executed", "delivered"),
                                          ("command", "pending", None)])
                        self.assertEqual(post.press.call_count, 2)
                    finally:
                        desktop.close()
