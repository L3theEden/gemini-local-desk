"""Opt-in acceptance using an explicitly prepared blank Gemini temporary chat."""
import os
import queue
import sys
import tempfile
import time
import unittest
from pathlib import Path

from localdesk.desktop import DesktopBridge
from localdesk.engine import Engine
from localdesk.mac_chat import MacChat
from localdesk.protocol import parse_bridge_request
from localdesk.server import DeskServer

QUESTION = "介绍下这个项目是做什么的？"
MODE = os.environ.get("LOCALDESK_MAC_INTRO_TEST", "")


@unittest.skipUnless(sys.platform == "darwin" and MODE in {"opening", "in-chat"},
                     "Requires an intentionally prepared temporary Gemini chat")
class NativeProjectIntro(unittest.TestCase):
    def test_synthetic_project_intro(self):
        answers = queue.Queue()

        class Chat(MacChat):
            asked = MODE == "opening"

            def _post(self, text, baseline, *, initial):
                if initial:
                    editor, _, _ = self._view()
                    title = editor.text("AXDescription").lower()
                    if not any(hint in title for hint in ("临时", "臨時", "temporary")):
                        raise ValueError("请手动准备中英文界面的空白临时对话再运行验收。")
                super()._post(text, baseline, initial=initial)

            def poll(self):
                text = super().poll()
                if text:
                    try:
                        parse_bridge_request(text)
                    except ValueError:
                        if self.asked:
                            answers.put(text)
                        else:
                            self.asked = True
                            self.send(QUESTION)  # Simulate the user typing in this bound chat only.
                return text

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "README.md").write_text("# 冷柜巡检\n这个项目整理冷柜温度记录，发现异常时生成巡检报告。", encoding="utf-8")
            with DeskServer(Engine(root, {}), root, {}) as server:
                worker = DesktopBridge(server, factory=Chat)
                server.dispatch("/api/policy", {"mode": "read"})
                body = {"kind": "mac", "question": QUESTION if MODE == "opening" else ""}
                bridge = server.dispatch("/api/bridge/start", body)["id"]
                try:
                    deadline = time.monotonic() + 120
                    while time.monotonic() < deadline:
                        overview = server.dispatch("/api/overview", {})
                        self.assertIsNone(overview["bridge_error"])
                        try:
                            answer = answers.get(timeout=0.4)
                        except queue.Empty:
                            continue
                        self.assertIn("冷柜", answer)
                        self.assertIn("温度", answer)
                        return
                    self.fail("未在时限内收到项目介绍")
                finally:
                    server.dispatch("/api/bridge/stop", {"bridge": bridge})
                    worker.close()
