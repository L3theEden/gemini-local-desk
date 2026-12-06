"""Workspace isolation, persisted transcripts and explicit reference integration."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from localdesk.engine import Engine
from localdesk.server import DeskServer, RequestError


class V2WorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "one"
        self.other = self.base / "two"
        self.root.mkdir()
        self.other.mkdir()
        self.state = self.base / "state"
        (self.root / "README.md").write_text("# one\nfirst workspace\n", encoding="utf-8")
        (self.other / "README.md").write_text("# two\nsecond workspace\n", encoding="utf-8")
        self.desk = self.make_desk(self.root)
        self.serial = 0
        self.bridge = None

    def make_desk(self, root):
        desk = DeskServer(Engine(root), root, state_dir=self.state)
        self.addCleanup(desk.server_close)
        return desk

    def api(self, route, **body):
        return self.desk.dispatch("/api/" + route, body)

    def peer(self, route, **body):
        return self.api("bridge/" + route, bridge=self.bridge, **body)

    def start(self, text="", **kwargs):
        response = self.api("bridge/start", kind="web", question=text, **kwargs)
        self.bridge = response["id"]
        return response

    def ready(self):
        key = self.desk.bridge.chat.question_id or "answer-" + str(self.serial)
        return self.peer("answer", id=key, text="已完成。")

    def apply(self, tool, **args):
        self.serial += 1
        key = "request-" + str(self.serial)
        reply = self.peer("request", id=key, text=json.dumps({"tool": tool, "args": args}))
        if reply["state"] == "pending":
            self.api("execute", id=reply["preview"]["id"])
            reply = self.peer("status")
        result = json.loads(reply["reply"])["result"]
        self.peer("ack", id=key)
        return result

    def test_restart_loads_full_visible_history_with_true_failed_command_and_no_live_controls(self):
        first = self.start("做一个摘要")
        self.ready()
        self.api("policy", mode="write")
        changed = self.apply("write", path="notes.md", content="# 笔记\n")
        script = self.root / "fail.py"
        script.write_text("import sys\nsys.exit(7)\n", encoding="utf-8")
        command = subprocess.list2cmdline([sys.executable, "fail.py"]) if os.name == "nt" else shlex.join([sys.executable, "fail.py"])
        self.assertEqual(self.apply("command", command=command)["exit_code"], 7)
        self.ready()
        session_id = self.api("workspaces")["current_session"]
        self.desk.server_close()
        self.desk = self.make_desk(self.root)
        history = self.api("sessions/history", id=session_id)
        self.assertTrue(history["read_only"])
        self.assertFalse(history["can_send"])
        self.assertIsNone(history["bridge"])
        self.assertEqual(history["messages"][0]["text"], "做一个摘要")
        self.assertTrue(any(row.get("tool") == "write" and row["state"] == "executed" for row in history["messages"]))
        self.assertNotIn(changed["checkpoint_id"], json.dumps(history))
        command_row = next(row for row in history["messages"] if row.get("tool") == "command")
        self.assertEqual(command_row["state"], "error")
        self.assertEqual(json.loads(command_row["result"])["result"]["exit_code"], 7)
        self.assertEqual(self.api("chat/history")["messages"], [])
        self.assertEqual(self.api("session")["mode"], "write")
        self.assertIsNone(self.desk.git_grant)
        self.assertNotEqual(first["id"], self.desk.bridge)

    def test_workspace_switch_guards_pending_and_invalidates_old_ticket_then_scopes_new_tools(self):
        self.api("policy", mode="ask")
        ticket = self.api("preview", text=json.dumps({"tool": "write", "args": {"path": "old.txt", "content": "old"}}))
        with self.assertRaises(RequestError) as blocked:
            self.api("workspace/switch", path=str(self.other))
        self.assertEqual(blocked.exception.status, 409)
        self.assertEqual(self.desk.engine.root, self.root)
        self.api("cancel", id=ticket["id"])
        self.api("policy", mode="all")
        # A session Git grant may never cross project boundaries.
        try:
            self.api("git-policy", level="write")
        except ValueError:
            pass  # Git may be unavailable on a minimal runner.
        switched = self.api("workspace/switch", path=str(self.other))
        self.assertEqual(switched["workspace"], str(self.other))
        self.assertIsNone(self.desk.git_grant)
        self.assertEqual(self.desk.engine.root, self.other)
        with self.assertRaises(RequestError):
            self.api("execute", id=ticket["id"])
        self.start()
        listing = self.apply("list", path=".")
        self.assertIn("README.md", [entry["name"] for entry in listing["entries"]])
        read = self.apply("read", path="README.md")
        self.assertIn("second workspace", read["text"])
        self.api("policy", mode="write")
        self.apply("write", path="new.txt", content="new")
        self.assertEqual((self.other / "new.txt").read_text(encoding="utf-8"), "new")
        self.assertFalse((self.root / "new.txt").exists())
        self.assertFalse((self.root / "old.txt").exists())

    def test_switch_is_rejected_while_real_engine_command_is_running(self):
        self.start()
        self.ready()
        pending = self.peer("request", id="slow", text=json.dumps({"tool": "command", "args": {"command": "echo synthetic"}}))
        entered, release = threading.Event(), threading.Event()
        actual = self.desk.engine.execute

        def controlled(plan, **kwargs):
            entered.set()
            release.wait(5)
            return actual(plan, **kwargs)

        failure = []
        def execute():
            try:
                self.api("execute", id=pending["preview"]["id"])
            except Exception as exc:
                failure.append(exc)
        with patch.object(self.desk.engine, "execute", side_effect=controlled):
            thread = threading.Thread(target=execute)
            thread.start()
            try:
                self.assertTrue(entered.wait(3))
                with self.assertRaises(RequestError) as blocked:
                    self.api("workspace/switch", path=str(self.other))
                self.assertEqual(blocked.exception.status, 409)
                self.assertEqual(self.desk.engine.root, self.root)
            finally:
                release.set()
                thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(failure, [])

    def test_explicit_refs_work_in_ask_mode_initial_and_followup_retry_keeps_first_read(self):
        self.api("policy", mode="ask")
        opening = self.start("总结 @README.md", refs=["README.md"])
        self.assertIn("first workspace", opening["prompt"])
        self.assertEqual(self.api("chat/history")["messages"][0]["text"], "总结 @README.md")
        self.assertEqual(self.desk.pending, {})
        self.ready()
        text = "  继续\n原文  "
        self.api("chat/send", bridge=self.bridge, id="with-ref", text=text, refs=["README.md"])
        wire = self.peer("status")["outbound"]["text"]
        self.assertIn("first workspace", wire)
        (self.root / "README.md").write_text("changed after send", encoding="utf-8")
        self.api("chat/send", bridge=self.bridge, id="with-ref", text=text, refs=["README.md"])
        self.assertEqual(self.peer("status")["outbound"]["text"], wire)
        with self.assertRaises(RequestError) as changed:
            self.api("chat/send", bridge=self.bridge, id="with-ref", text=text, refs=[])
        self.assertEqual(changed.exception.status, 409)
        self.peer("delivered", id="with-ref")
        self.peer("answer", id="with-ref", text="确认")
        self.api("chat/send", bridge=self.bridge, id="raw", text=text)
        self.assertEqual(self.peer("status")["outbound"]["text"], text)

    def test_ask_mode_does_not_read_project_context_until_user_explicitly_references(self):
        self.api("policy", mode="ask")
        with patch.object(self.desk.engine, "execute", wraps=self.desk.engine.execute) as read:
            response = self.start("你好")
            self.assertEqual(read.call_count, 0)
            self.assertNotIn("first workspace", response["prompt"])

    def test_handoff_has_actual_failed_exit_and_changed_paths_then_links_new_session(self):
        self.start("修复项目")
        self.api("policy", mode="write")
        self.apply("read", path="README.md")
        self.apply("write", path="result.md", content="# changed\n")
        script = self.root / "fail.py"
        script.write_text("import sys\nprint('real failure')\nsys.exit(7)\n", encoding="utf-8")
        command = subprocess.list2cmdline([sys.executable, "fail.py"]) if os.name == "nt" else shlex.join([sys.executable, "fail.py"])
        failed = self.apply("command", command=command)
        self.assertEqual(failed["exit_code"], 7)
        self.ready()
        parent = self.api("workspaces")["current_session"]
        package = self.api("handoff/preview", next_goal="继续修复")
        self.assertEqual(package["context"]["latest_command"]["exit_code"], 7)
        self.assertEqual(package["context"]["latest_command"]["status"], "error")
        self.assertIn("README.md", package["context"]["read_paths"])
        self.assertEqual(package["context"]["changed_files"][0]["path"], "result.md")
        prepared = self.api("handoff/prepare", next_goal="继续修复")
        self.assertTrue(prepared["ok"])
        opened = self.start()
        self.assertIn("继续修复", opened["prompt"])
        self.assertIn('"exit_code":7', opened["prompt"])
        self.assertIn('command {command', opened["prompt"])
        new_id = self.api("workspaces")["current_session"]
        self.assertNotEqual(new_id, parent)
        self.assertEqual(self.api("sessions/history", id=new_id)["session"]["parent_id"], parent)
        self.assertFalse(self.api("workspaces")["handoff_pending"])

    def test_handoff_can_start_from_archived_history_session_and_keeps_conclusion(self):
        first = self.start("排查构建失败")
        self.peer("answer", id=first["question_id"], text="已定位到 build.py 缺少路径校验，下一步准备补单测。")
        saved_id = self.api("workspaces")["current_session"]
        self.api("bridge/stop", bridge=self.bridge)
        self.bridge = None
        preview = self.api("handoff/preview", session_id=saved_id, next_goal="补写单元测试")
        self.assertIn("已定位到 build.py 缺少路径校验", preview["context"]["last_conclusion"])
        prepared = self.api("handoff/prepare", session_id=saved_id, next_goal="补写单元测试")
        self.assertTrue(prepared["ok"])
        opened = self.start()
        self.assertIn("补写单元测试", opened["prompt"])
        self.assertIn("已定位到 build.py 缺少路径校验", opened["prompt"])
        resumed_id = self.api("workspaces")["current_session"]
        self.assertEqual(self.api("sessions/history", id=resumed_id)["session"]["parent_id"], saved_id)


if __name__ == "__main__":
    unittest.main()
