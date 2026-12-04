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
        self.questions = queue.Queue()
        self.draft = ""
        self.closed = threading.Event()
        self.prompt = None
        self.fail_send = False
        self.awaiting_reply = False
        self.stale_tool = False

    def check_tool_turn(self):
        if self.stale_tool:
            raise ValueError("原聊天轮次已改变")

    def start(self, prompt):
        self.prompt = prompt

    def poll(self):
        try:
            return self.messages.get_nowait()
        except queue.Empty:
            return None

    def send(self, text, *, wait_for_draft=False):
        if self.fail_send:
            raise ValueError("聊天已经切换")
        if self.draft and wait_for_draft:
            return False
        if text.startswith('{"result":'):
            self.results.put(json.loads(text)["result"])
        else:
            self.questions.put(text)
        return True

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

    def test_workbench_questions_native_answers_and_draft_recovery(self):
        def history():
            return self.server.dispatch("/api/chat/history", {})

        self.chat.messages.put("本机工具已连接")
        self.wait_for(lambda: history()["can_send"])
        self.assertFalse(history()["messages"])
        for question_id, question, answer in [
            ("q1", "介绍下这个项目是做什么的？", "README 说这是风速记录仪。"),
            ("q2", "单位是什么？", "使用米每秒。"),
        ]:
            with self.subTest(question_id=question_id):
                self.chat.draft = "别覆盖我的草稿"
                self.server.dispatch("/api/chat/send", {"bridge": self.bridge, "id":question_id, "text":question})
                self.wait_for(lambda: history()["state"] == "waiting_user")
                self.assertEqual(self.chat.draft, "别覆盖我的草稿")
                self.assertTrue(self.chat.questions.empty())
                self.chat.draft = ""
                posted = self.chat.questions.get(timeout=4)
                self.assertEqual(posted.split("\n\n", 1)[1], question)
                self.assertIn('"tool":"read"', posted)
                self.chat.messages.put(answer)
                self.wait_for(lambda: history()["can_send"])
                self.assertEqual([m["text"] for m in history()["messages"][-2:]], [question, answer])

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

    def test_live_native_turn_change_revokes_pending_approval(self):
        self.chat.ask("write", path="note.txt", content="stale")
        self.wait_for(lambda: self.status().get("preview"))
        ticket = self.status()["preview"]["id"]
        self.chat.stale_tool = True
        self.assertTrue(self.chat.closed.wait(4))
        with self.assertRaises(ValueError):
            self.server.dispatch("/api/execute", {"id": ticket})
        self.assertFalse((self.root / "note.txt").exists())

    def test_questionnaire_waits_for_one_complete_answer_in_the_bound_mac_chat(self):
        self.server.dispatch("/api/policy", {"mode": "all"})
        questions = [{"id": "format", "question": "用哪种格式？", "options": ["正文", "表格"]},
                     {"id": "topics", "question": "要哪些内容？", "options": ["摘要", "示例"], "multiple": True}]
        self.chat.ask("ask_user", questions=questions)
        self.wait_for(lambda: self.status().get("preview"))
        preview = self.status()["preview"]
        self.assertEqual(preview["tool"], "ask_user")
        self.assertTrue(self.chat.results.empty())
        answers = {"format": {"selected": ["表格"], "text": ""},
                   "topics": {"selected": ["摘要", "示例"], "text": "示例使用中文"}}
        self.chat.draft = "先保留这段草稿"
        result = self.server.dispatch("/api/questions/submit", {"id": preview["id"], "answers": answers})
        self.wait_for(lambda: self.status()["chat_state"] == "waiting_user")
        self.assertTrue(self.chat.results.empty())
        self.chat.draft = ""
        self.assertEqual(self.chat.results.get(timeout=4), result["result"])
        self.wait_for(lambda: self.status()["state"] == "idle")
        self.chat.messages.put("我会把中文示例和摘要整理成表格。")
        self.wait_for(lambda: self.server.dispatch("/api/chat/history", {})["can_send"])
        self.assertEqual(self.server.dispatch("/api/chat/history", {})["messages"][-1]["text"],
                         "我会把中文示例和摘要整理成表格。")

    def test_slow_native_reply_can_still_complete_after_status_hint(self):
        self.desktop.reply_hint_after = 0.01
        self.wait_for(lambda: self.status()["chat_state"] == "waiting_user")
        self.chat.messages.put("连接完成")
        self.wait_for(lambda: self.status()["can_send"])
