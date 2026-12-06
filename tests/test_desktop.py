import json
import queue
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from localdesk.desktop import DesktopBridge
from localdesk.engine import Engine
from localdesk.mac_ax import MacBridgeError
from localdesk.server import DeskServer


class ChatDouble:
    def __init__(self):
        self.messages = queue.Queue()
        self.results = queue.Queue()
        self.questions = queue.Queue()
        self.draft = ""
        self.closed = threading.Event()
        self.prompt = None
        self.marker = None
        self.fail_send = False
        self.awaiting_reply = False
        self.stale_tool = False

    def check_tool_turn(self):
        if self.stale_tool:
            raise ValueError("原聊天轮次已改变")

    def start(self, prompt):
        self.marker = "[Local Desk 01234567890123456789]"
        self.prompt = prompt

    def resume(self, marker):
        self.marker = marker

    def pair(self, prompt, expected_reply):
        self.marker = "pair:" + "ab" * 32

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
        self.marker = None
        self.closed.set()

    def ask(self, name, **args):
        self.messages.put(json.dumps({"tool": name, "args": args}))


class ApprovalDeadlineTests(unittest.TestCase):
    def make_desktop(self):
        desktop = DesktopBridge(SimpleNamespace())
        desktop.active = ("bridge",)
        return desktop

    def test_early_future_timeout_retries_until_absolute_deadline(self):
        desktop = self.make_desktop()
        observation = Mock(spec=Future)
        observation.result.side_effect = FutureTimeout
        with patch("localdesk.desktop.Future", return_value=observation), patch(
                "localdesk.desktop.time.monotonic", side_effect=(100.0, 100.75, 101.0)):
            with self.assertRaisesRegex(ValueError, "过期"):
                desktop.verify_approval("bridge", "ticket", 101.0)
        self.assertEqual(observation.result.call_args_list, [call(timeout=1.0), call(timeout=0.25)])
        self.assertIsNone(desktop.approval)

    def test_fresh_observation_before_deadline_survives_early_timeout(self):
        desktop = self.make_desktop()
        observation = Mock(spec=Future)
        observation.result.side_effect = [FutureTimeout, None]
        with patch("localdesk.desktop.Future", return_value=observation), patch(
                "localdesk.desktop.time.monotonic", side_effect=(100.0, 100.75)):
            desktop.verify_approval("bridge", "ticket", 101.0)
        self.assertEqual(observation.result.call_args_list, [call(timeout=1.0), call(timeout=0.25)])
        self.assertIsNone(desktop.approval)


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

    def pause_native_checks(self, *numbers):
        """Pause numbered observations without changing which thread owns the chat."""
        gates = {n: (threading.Event(), threading.Event()) for n in numbers}
        original = self.chat.check_tool_turn
        count = 0
        def check():
            nonlocal count
            count += 1
            if count in gates:
                entered, proceed = gates[count]
                entered.set()
                if not proceed.wait(4):
                    raise ValueError("测试核验未释放")
            original()
        self.chat.check_tool_turn = check
        for _, proceed in gates.values():
            self.addCleanup(proceed.set)
        return [gates[n] for n in numbers]

    def resume_into(self, next_chat):
        self.desktop.factory = lambda: next_chat
        with patch.object(sys, "platform", "darwin"):
            return self.server.dispatch("/api/bridge/resume", {"bridge": self.bridge})["id"]

    def test_manual_pair_binds_without_sending_and_can_resume_its_own_anchor(self):
        self.chat.ask("write", path="before-pair.txt", content="old")
        self.wait_for(lambda: self.status().get("preview"))
        self.server.dispatch("/api/bridge/stop", {"bridge": self.bridge})
        self.assertTrue(self.chat.closed.wait(4))
        paired = ChatDouble()
        self.desktop.factory = lambda: paired
        with patch.object(sys, "platform", "darwin"), patch.object(paired, "pair", wraps=paired.pair) as verify:
            offer = self.server.dispatch("/api/bridge/pair/begin", {})
            self.assertTrue(self.desktop.can_resume(self.bridge))
            verify.assert_not_called()
            connected = self.server.dispatch("/api/bridge/pair/finish", {"id": offer["id"]})
            verify.assert_called_once()
            prompt, expected = verify.call_args.args
            self.assertEqual(prompt, offer["prompt"])
            self.assertIn(expected, prompt)
            self.assertTrue(expected.strip())
        self.assertIsNone(paired.prompt)
        self.assertTrue(paired.questions.empty())
        self.assertTrue(paired.results.empty())
        self.assertFalse((self.root / "before-pair.txt").exists())
        self.bridge = connected["id"]
        self.server.dispatch("/api/chat/send", {"bridge": self.bridge, "id": "current", "text": "核对新回合"})
        self.assertEqual(paired.questions.get(timeout=4), "核对新回合")
        paired.messages.put("这一轮已完成。")
        self.wait_for(lambda: self.status()["can_send"])
        anchor = paired.marker
        self.server.dispatch("/api/bridge/stop", {"bridge": self.bridge})
        fresh = ChatDouble()
        resumed = self.resume_into(fresh)
        self.assertEqual(fresh.marker, anchor)
        self.assertIsNone(fresh.prompt)
        self.assertEqual(self.server.dispatch("/api/bridge/status", {"bridge": resumed})["state"], "idle")

    def test_mismatched_manual_pair_preserves_bookmark_and_never_runs_a_worker(self):
        original_marker = self.chat.marker
        self.server.dispatch("/api/bridge/stop", {"bridge": self.bridge})
        wrong = ChatDouble()
        self.desktop.factory = lambda: wrong
        with patch.object(sys, "platform", "darwin"), patch.object(wrong, "poll") as poll:
            offer = self.server.dispatch("/api/bridge/pair/begin", {})
            with patch.object(wrong, "pair", side_effect=ValueError("未核对到本次确认短语")):
                with self.assertRaisesRegex(ValueError, "确认短语"):
                    self.server.dispatch("/api/bridge/pair/finish", {"id": offer["id"]})
            poll.assert_not_called()
        self.assertTrue(wrong.closed.is_set())
        self.assertTrue(self.desktop.can_resume(self.bridge))
        self.assertIsNone(wrong.prompt)
        fresh = ChatDouble()
        self.resume_into(fresh)
        self.assertEqual(fresh.marker, original_marker)

    def test_resume_preserves_marker_without_reposting_or_reviving_approval(self):
        marker = self.chat.marker
        self.chat.ask("write", path="stale.txt", content="old")
        self.wait_for(lambda: self.status().get("preview"))
        ticket = self.status()["preview"]["id"]
        self.server.dispatch("/api/bridge/stop", {"bridge": self.bridge})
        self.assertTrue(self.chat.closed.wait(4))
        self.assertTrue(self.desktop.can_resume(self.bridge))

        fresh = ChatDouble()
        resumed = self.resume_into(fresh)
        self.assertNotEqual(resumed, self.bridge)
        self.assertEqual(fresh.marker, marker)
        self.assertIsNone(fresh.prompt)
        self.assertTrue(fresh.questions.empty())
        self.assertTrue(fresh.results.empty())
        with self.assertRaises(ValueError):
            self.server.dispatch("/api/execute", {"id": ticket})
        self.assertFalse((self.root / "stale.txt").exists())
        self.server.dispatch("/api/chat/send", {"bridge": resumed, "id": "next", "text": "继续校准"})
        self.assertEqual(fresh.questions.get(timeout=4), "继续校准")
        fresh.messages.put("校准已完成。")
        self.wait_for(lambda: self.server.dispatch("/api/chat/history", {})["messages"][-1]["text"] == "校准已完成。")
        self.server.dispatch("/api/bridge/stop", {"bridge": resumed})
        self.assertTrue(self.desktop.can_resume(resumed))
        self.assertFalse(self.desktop.can_resume(self.bridge))
        self.desktop.close()
        self.assertFalse(self.desktop.can_resume(resumed))

    def test_failed_rebind_after_transport_error_retains_the_last_good_bookmark(self):
        marker = self.chat.marker
        self.chat.fail_send = True
        self.server.dispatch("/api/policy", {"mode": "read"})
        self.chat.ask("list", path=".")
        self.assertTrue(self.chat.closed.wait(4))
        wrong = ChatDouble()
        with patch.object(wrong, "resume", side_effect=ValueError("请打开原聊天")) as bind:
            with self.assertRaisesRegex(ValueError, "原聊天"):
                self.resume_into(wrong)
            bind.assert_called_once_with(marker)
        self.assertTrue(wrong.closed.is_set())
        self.assertTrue(self.desktop.can_resume(self.bridge))
        fresh = ChatDouble()
        resumed = self.resume_into(fresh)
        self.assertEqual(fresh.marker, marker)
        self.assertIsNone(fresh.prompt)
        self.assertEqual(self.server.dispatch("/api/bridge/status", {"bridge": resumed})["state"], "idle")

    def test_failed_new_chat_start_cannot_replace_the_previous_marker(self):
        self.server.dispatch("/api/bridge/stop", {"bridge": self.bridge})
        wrong = ChatDouble()
        self.desktop.factory = lambda: wrong
        with patch.object(wrong, "start", side_effect=ValueError("当前聊天非空")):
            with patch.object(sys, "platform", "darwin"), self.assertRaisesRegex(ValueError, "非空"):
                self.server.dispatch("/api/bridge/start", {"kind": "mac"})
        self.assertTrue(wrong.closed.is_set())
        self.assertTrue(self.desktop.can_resume(self.bridge))

    def test_workbench_remains_readable_while_native_resume_verifies_the_window(self):
        self.server.dispatch("/api/bridge/stop", {"bridge": self.bridge})
        fresh = ChatDouble()
        entered, finish_binding = threading.Event(), threading.Event()
        attached, publish, premature = threading.Event(), threading.Event(), threading.Event()
        bind, dispatch = self.server.on_bridge_resume, self.server.dispatch

        def verify(marker):
            entered.set()
            self.assertTrue(finish_binding.wait(4))
            fresh.marker = marker

        def before_publish(old, new):
            bind(old, new)
            attached.set()
            self.assertTrue(publish.wait(4))

        def observe(route, body):
            if route == "/api/bridge/status" and body["bridge"] != self.bridge and not publish.is_set():
                premature.set()
            return dispatch(route, body)

        fresh.resume = verify
        self.server.on_bridge_resume = before_publish
        self.server.dispatch = observe
        with ThreadPoolExecutor(max_workers=2) as pool:
            restore = pool.submit(self.resume_into, fresh)
            try:
                self.assertTrue(entered.wait(4))
                overview = pool.submit(dispatch, "/api/overview", {}).result(timeout=2)
                self.assertIsNone(overview["bridge"])
                finish_binding.set()
                self.assertTrue(attached.wait(4))
                self.assertFalse(premature.wait(0.05))
            finally:
                finish_binding.set()
                publish.set()
            resumed = restore.result(timeout=4)
            fresh.messages.put("新轮次")
            self.wait_for(lambda: any(m["text"] == "新轮次" for m in dispatch("/api/chat/history", {})["messages"]))
            self.assertEqual(dispatch("/api/overview", {})["bridge"]["id"], resumed)

    def test_old_poll_finishing_after_resume_cannot_dispatch_to_new_worker(self):
        entered, release = threading.Event(), threading.Event()

        def late_poll():
            entered.set()
            release.wait(4)
            return '{"tool":"write","args":{"path":"stale.txt","content":"old"}}'

        self.chat.poll = late_poll
        self.server.dispatch("/api/policy", {"mode": "all"})
        self.assertTrue(entered.wait(4))
        try:
            self.server.dispatch("/api/bridge/stop", {"bridge": self.bridge})
            fresh = ChatDouble()
            resumed = self.resume_into(fresh)
        finally:
            release.set()
        self.assertTrue(self.chat.closed.wait(4))
        self.desktop.stop("mac", self.bridge)
        fresh.ask("write", path="new.txt", content="fresh")
        self.assertEqual(fresh.results.get(timeout=4)["bytes_written"], 5)
        self.assertFalse((self.root / "stale.txt").exists())
        self.assertEqual((self.root / "new.txt").read_text(), "fresh")
        self.assertEqual(self.server.dispatch("/api/overview", {})["bridge"]["id"], resumed)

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
                self.assertEqual(posted, question)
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

    def test_native_tool_help_uses_normal_result_ack_in_ask_mode(self):
        self.chat.ask("tool_help", tool="read")
        result = self.chat.results.get(timeout=4)
        self.assertEqual(result["tool"], "tool_help")
        self.assertIn("files", json.dumps(result, ensure_ascii=False))
        self.wait_for(lambda: self.status()["state"] == "idle")
        self.assertFalse(self.server.pending)
        self.chat.ask("command", command="echo unchanged")
        self.wait_for(lambda: self.status().get("preview"))
        self.assertEqual(self.status()["preview"]["tool"], "command")

    def test_uncertain_native_send_stops_without_reexecuting(self):
        self.server.diagnostics = Mock()
        self.server.dispatch("/api/policy", {"mode":"all"})
        self.chat.fail_send = True
        self.chat.ask("write", path="note.txt", content="once")
        self.assertTrue(self.chat.closed.wait(4))
        overview = self.server.dispatch("/api/overview", {})
        self.assertIsNone(overview["bridge"])
        self.assertEqual(overview["bridge_error"], "聊天已经切换")
        self.assertEqual((self.root / "note.txt").read_text(), "once")
        self.assertEqual([entry for entry in self.server.diagnostics.record.call_args_list if entry.args[0] == "mac"],
                         [call("mac", "reply_received"), call("mac", "send_started"),
                          call("mac", "send_failed"), call("mac", "disconnected")])

    def test_native_diagnostics_record_access_and_receipt_codes_without_error_text(self):
        self.server.diagnostics = Mock()
        with patch.object(self.chat, "send", side_effect=MacBridgeError("send_receipt_timeout", "PRIVATE tool output")):
            self.server.dispatch("/api/policy", {"mode": "read"})
            self.chat.ask("list", path=".")
            self.assertTrue(self.chat.closed.wait(4))
            self.server.diagnostics.record.assert_any_call("mac", "send_receipt_timeout")
        wrong = ChatDouble()
        with patch.object(wrong, "resume", side_effect=MacBridgeError("accessibility_denied", "PRIVATE local username")):
            with self.assertRaises(ValueError):
                self.resume_into(wrong)
            self.server.diagnostics.record.assert_any_call("mac", "accessibility_denied")
        native_events = [entry for entry in self.server.diagnostics.record.call_args_list if entry.args[0] == "mac"]
        self.assertTrue(all(len(entry.args) == 2 and not entry.kwargs for entry in native_events))
        self.assertNotIn("PRIVATE", repr(native_events))

    def test_stalled_native_reply_is_only_recorded_once_per_turn(self):
        self.server.diagnostics = Mock()
        self.desktop.reply_hint_after = 0
        self.wait_for(lambda: call("mac", "reply_delayed") in self.server.diagnostics.record.call_args_list)
        previous = self.server.diagnostics.record.call_args_list.count(call("mac", "reply_delayed"))
        polled = threading.Event()
        count = 0
        original = self.chat.poll
        def poll():
            nonlocal count
            count += 1
            if count >= 8:
                polled.set()
            return original()
        with patch.object(self.chat, "poll", side_effect=poll):
            self.assertTrue(polled.wait(3))
        self.assertEqual(self.server.diagnostics.record.call_args_list.count(call("mac", "reply_delayed")), previous)

    def test_live_native_turn_change_revokes_pending_approval(self):
        self.chat.ask("write", path="note.txt", content="stale")
        self.wait_for(lambda: self.status().get("preview"))
        ticket = self.status()["preview"]["id"]
        self.chat.stale_tool = True
        self.assertTrue(self.chat.closed.wait(4))
        with self.assertRaises(ValueError):
            self.server.dispatch("/api/execute", {"id": ticket})
        self.assertFalse((self.root / "note.txt").exists())

    def test_approval_requires_an_observation_started_after_the_click(self):
        (background, release), (fresh, confirm) = self.pause_native_checks(2, 3)
        self.chat.ask("command", command="echo checked > sample.log")
        self.assertTrue(background.wait(3))
        ticket = self.status()["preview"]["id"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            approved = pool.submit(self.server.dispatch, "/api/execute", {"id": ticket})
            self.wait_for(lambda: self.desktop.approval is not None)
            with self.assertRaisesRegex(ValueError, "正在核对"):
                pool.submit(self.server.dispatch, "/api/execute", {"id": ticket}).result(timeout=1)
            self.assertIsNone(self.server.dispatch("/api/overview", {})["command"])
            release.set()
            self.assertTrue(fresh.wait(3))
            self.assertFalse(approved.done())
            self.assertFalse((self.root / "sample.log").exists())
            confirm.set()
            self.assertEqual(approved.result(timeout=3)["result"]["exit_code"], 0)
        self.assertEqual((self.root / "sample.log").read_text().strip(), "checked")
        self.assertEqual(self.chat.results.get(timeout=3)["tool"], "command")
        with self.assertRaises(ValueError):
            self.server.dispatch("/api/execute", {"id": ticket})

    def test_native_turn_failure_wakes_waiting_approval_without_execution(self):
        (entered, release), = self.pause_native_checks(2)
        self.chat.ask("write", path="note.txt", content="stale")
        self.assertTrue(entered.wait(3))
        ticket = self.status()["preview"]["id"]
        with ThreadPoolExecutor() as pool:
            approved = pool.submit(self.server.dispatch, "/api/execute", {"id": ticket})
            self.wait_for(lambda: self.desktop.approval is not None)
            self.chat.stale_tool = True
            release.set()
            with self.assertRaisesRegex(ValueError, "原聊天轮次已改变"):
                approved.result(timeout=2)
        self.assertTrue(self.chat.closed.wait(2))
        self.assertFalse((self.root / "note.txt").exists())

    def assert_ticket_withdrawn_during_verification(self, withdraw, *, wakes_approval=True):
        (background, release), (fresh, confirm) = self.pause_native_checks(2, 3)
        self.chat.ask("write", path="note.txt", content="stale")
        self.assertTrue(background.wait(3))
        ticket = self.status()["preview"]["id"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            approved = pool.submit(self.server.dispatch, "/api/execute", {"id": ticket})
            self.wait_for(lambda: self.desktop.approval is not None)
            release.set()
            self.assertTrue(fresh.wait(3))
            pool.submit(withdraw, ticket).result(timeout=1)
            if not wakes_approval:
                confirm.set()
            with self.assertRaises(ValueError):
                approved.result(timeout=2)
            confirm.set()
        self.assertFalse((self.root / "note.txt").exists())

    def test_reject_during_approval_cannot_revive_ticket(self):
        self.assert_ticket_withdrawn_during_verification(lambda ticket: self.server.dispatch("/api/cancel", {"id": ticket}))
        self.assertTrue(self.chat.results.get(timeout=3)["cancelled"])

    def test_disconnect_during_approval_cannot_revive_ticket(self):
        self.assert_ticket_withdrawn_during_verification(lambda ticket: self.server.dispatch("/api/bridge/stop", {"bridge": self.bridge}))

    def test_expiry_during_approval_cannot_revive_ticket(self):
        def expire(ticket):
            with self.server.work_lock:
                self.server.pending[ticket].expires = 0
        self.assert_ticket_withdrawn_during_verification(expire, wakes_approval=False)
        self.assertIn("过期", self.chat.results.get(timeout=3)["error"])

    def test_late_positive_check_after_the_ticket_deadline_cannot_authorize_execution(self):
        (background, release), (fresh, confirm) = self.pause_native_checks(2, 3)
        self.server.ttl = 0.4
        self.chat.ask("write", path="note.txt", content="once")
        self.assertTrue(background.wait(3))
        ticket = self.status()["preview"]["id"]
        with ThreadPoolExecutor() as pool:
            expired = pool.submit(self.server.dispatch, "/api/execute", {"id": ticket})
            self.wait_for(lambda: self.desktop.approval is not None)
            release.set()
            self.assertTrue(fresh.wait(3))
            with self.assertRaisesRegex(ValueError, "过期"):
                expired.result(timeout=2)
            self.assertNotIn(ticket, self.server.pending)
            self.assertFalse((self.root / "note.txt").exists())
            confirm.set()
        self.assertIn("过期", self.chat.results.get(timeout=3)["error"])
        self.wait_for(lambda: self.status()["state"] == "idle")
        self.server.ttl = 300
        self.chat.ask("write", path="note.txt", content="new")
        self.wait_for(lambda: self.status().get("preview"))
        fresh_ticket = self.status()["preview"]["id"]
        self.assertNotEqual(fresh_ticket, ticket)
        self.assertEqual(self.server.dispatch("/api/execute", {"id": fresh_ticket})["result"]["bytes_written"], 3)
        self.assertEqual((self.root / "note.txt").read_text(), "new")

    def test_idle_poll_tolerates_two_transient_window_glitches_before_disconnecting(self):
        self.chat.messages.put("已连接")
        self.wait_for(lambda: self.server.dispatch("/api/chat/history", {})["can_send"])
        attempts = {"n": 0}
        original_poll = self.chat.poll
        def flaky_poll():
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise MacBridgeError("window_unavailable", "窗口暂时最小化")
            return original_poll()
        with patch.object(self.chat, "poll", side_effect=flaky_poll):
            self.chat.messages.put("恢复后的回答")
            self.wait_for(lambda: any(m["role"] == "assistant" and "恢复后的回答" in m["text"]
                                      for m in self.server.dispatch("/api/chat/history", {})["messages"]))
            self.assertEqual(self.status()["state"], "idle")
            self.assertGreaterEqual(attempts["n"], 3)
        # Three consecutive window glitches disconnect cleanly.
        with patch.object(self.chat, "poll", side_effect=MacBridgeError("window_unavailable", "窗口已关闭")):
            self.wait_for(lambda: self.server.dispatch("/api/overview", {})["bridge"] is None)
            self.assertIn("窗口已关闭", self.server.dispatch("/api/overview", {})["bridge_error"])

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
