"""Integration of approvals, recovery snapshots and model-facing receipts."""

import json
import tempfile
import unittest
from pathlib import Path

from localdesk.engine import Engine
from localdesk.server import DeskServer, RequestError


class V2ApprovalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.root = base / "project"
        self.root.mkdir()
        self.desk = DeskServer(Engine(self.root), self.root, {}, allowlist_path=base / "rules.json")
        self.addCleanup(self.desk.server_close)
        self.bridge = self.api("bridge/start", kind="web")["id"]
        self.serial = 0

    def api(self, route, **body):
        return self.desk.dispatch("/api/" + route, body)

    def peer(self, route, **body):
        return self.api("bridge/" + route, bridge=self.bridge, **body)

    def request(self, tool, **args):
        self.serial += 1
        key = "tool-" + str(self.serial)
        return key, self.peer("request", id=key, text=json.dumps({"tool": tool, "args": args}))

    def apply(self, tool, **args):
        key, response = self.request(tool, **args)
        if response["state"] == "pending":
            result = self.api("execute", id=response["preview"]["id"])["result"]
        else:
            result = json.loads(response["reply"])["result"]
        self.peer("ack", id=key)
        return result

    def ready(self):
        key = self.desk.bridge.chat.question_id or "answer-" + str(self.serial)
        self.peer("answer", id=key, text="已完成这一轮。")

    def test_remove_always_reviewed_except_recoverable_all_mode(self):
        target = self.root / "a.txt"
        for mode in ("ask", "read", "write", "all"):
            self.api("policy", mode=mode)
            target.write_text("original")
            key, response = self.request("remove", path="a.txt")
            if mode == "all":
                self.assertEqual(response["state"], "done")
                result = json.loads(response["reply"])["result"]
                self.assertTrue(result["checkpoint_id"])
                self.assertFalse(target.exists())
            else:
                self.assertEqual(response["state"], "pending")
                self.assertTrue(response["preview"]["destructive"])
                self.assertTrue(response["preview"]["recoverable"])
                self.api("cancel", id=response["preview"]["id"])
                self.assertEqual(target.read_text(), "original")
            self.peer("ack", id=key)

    def test_feedback_cancels_without_execution_and_is_sent_once(self):
        target = self.root / "a.txt"
        target.write_text("original")
        key, pending = self.request("edit", path="a.txt", edits=[{"old_text": "original", "new_text": "agent"}])
        ticket = pending["preview"]["id"]
        feedback = "保留公共接口，只改内部实现。"
        self.api("cancel", id=ticket, user_feedback=feedback)
        receipt = json.loads(self.peer("status")["reply"])["result"]
        self.assertEqual(receipt["status"], "cancelled")
        self.assertEqual(receipt["user_feedback"], feedback)
        self.assertEqual(target.read_text(), "original")
        with self.assertRaises(RequestError):
            self.api("execute", id=ticket)
        try:
            self.api("cancel", id=ticket, user_feedback=feedback)
        except RequestError:
            pass
        rows = [row for row in self.api("chat/history")["messages"] if row["role"] == "tool"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0]["result"])["result"]["user_feedback"], feedback)
        self.peer("ack", id=key)

    def test_feedback_validation_does_not_consume_pending_ticket(self):
        _, pending = self.request("write", path="new.txt", content="new")
        ticket = pending["preview"]["id"]
        for invalid in (False, "x" * 2001, "中" * 1000, "\ud800", "a\x00b"):
            with self.assertRaises((RequestError, ValueError)):
                self.api("cancel", id=ticket, user_feedback=invalid)
            self.assertIn(ticket, self.desk.pending)
        self.api("cancel", id=ticket, user_feedback="改成更短的文件名。")
        self.assertFalse((self.root / "new.txt").exists())

    def test_batch_feedback_preserved_while_other_independent_item_completes(self):
        body = json.dumps([
            {"tool": "command", "args": {"command": "echo should-not-run"}},
            {"tool": "list", "args": {"path": "."}},
        ])
        self.api("policy", mode="read")
        pending = self.peer("request", id="batch-feedback", text=body)
        response = self.api("cancel", id=pending["preview"]["id"], user_feedback="不要运行命令，只查看目录。")
        self.assertEqual(response["state"], "done")
        results = [row["result"] for row in json.loads(response["reply"])["results"]]
        self.assertEqual(results[0]["status"], "cancelled")
        self.assertIn("只查看目录", results[0]["user_feedback"])
        self.assertIn("entries", results[1])
        self.peer("ack", id="batch-feedback")

    def test_undo_conflict_is_reviewed_and_confirmation_rechecks_disk(self):
        target = self.root / "a.txt"
        target.write_text("original")
        self.api("policy", mode="write")
        changed = self.apply("write", path="a.txt", content="agent")
        self.ready()
        target.write_text("external")
        conflict = self.api("checkpoints/undo", id=changed["checkpoint_id"])
        self.assertEqual(conflict["status"], "conflict")
        self.assertEqual(target.read_text(), "external")
        target.write_text("new external edit")
        with self.assertRaises((RequestError, ValueError)):
            self.api("execute", id=conflict["preview_id"])
        self.assertEqual(target.read_text(), "new external edit")
        conflict = self.api("checkpoints/undo", id=changed["checkpoint_id"])
        self.api("execute", id=conflict["preview_id"])
        self.assertEqual(target.read_text(), "original")
        self.assertEqual(self.api("checkpoints")["changes"], [])

    def test_reverse_undo_all_continues_after_conflict_confirmation(self):
        for path in ("a.txt", "b.txt"):
            (self.root / path).write_text("original")
        self.api("policy", mode="write")
        self.apply("write", path="a.txt", content="agent-a")
        self.apply("write", path="b.txt", content="agent-b")
        self.ready()
        (self.root / "a.txt").write_text("external")
        response = self.api("checkpoints/undo_all")
        self.assertEqual((self.root / "b.txt").read_text(), "original")
        self.assertEqual(response["status"], "conflict")
        self.api("execute", id=response["preview_id"])
        self.assertEqual((self.root / "a.txt").read_text(), "original")
        self.assertTrue(all(cp["undone"] for cp in self.api("checkpoints")["checkpoints"]))

    def test_undo_sync_is_attached_once_then_plain_followup_is_unchanged(self):
        self.api("policy", mode="write")
        changed = self.apply("write", path="new.txt", content="agent")
        self.ready()
        self.assertEqual(self.api("overview")["pending_reverts"], 0)
        response = self.api("checkpoints/undo", id=changed["checkpoint_id"])
        self.assertIn(response["status"], ("undone", "reverted"))
        self.assertEqual(self.api("overview")["pending_reverts"], 1)
        self.api("chat/send", bridge=self.bridge, id="followup-one", text="继续")
        first = self.peer("status")["outbound"]["text"]
        self.assertIn("reverted_files", first)
        self.assertIn("new.txt", first)
        self.assertEqual(self.api("overview")["pending_reverts"], 0)
        self.peer("delivered", id="followup-one")
        self.peer("answer", id="followup-one", text="已核对。")
        raw = "  保留原话\n "
        self.api("chat/send", bridge=self.bridge, id="followup-two", text=raw)
        self.assertEqual(self.peer("status")["outbound"]["text"], raw)

    def test_undo_releases_checkpoint_budget_and_decorators_send_cleanly(self):
        self.api("policy", mode="write")
        changed = self.apply("write", path="note.txt", content="hello")
        self.ready()
        self.assertGreater(self.api("checkpoints")["usage"]["used_bytes"], 0)
        # Code annotations like @dataclass or @Override must not be rejected as file mentions.
        self.api("chat/send", bridge=self.bridge, id="decorator-msg", text="给 User 类加上 @dataclass 和 @Override 说明")
        self.assertEqual(self.peer("status")["outbound"]["text"], "给 User 类加上 @dataclass 和 @Override 说明")
        self.peer("delivered", id="decorator-msg")
        self.peer("answer", id="decorator-msg", text="好的。")
        self.api("checkpoints/undo", id=changed["checkpoint_id"])
        self.assertEqual(self.api("checkpoints")["usage"]["used_bytes"], 0)
        self.assertEqual(self.api("checkpoints")["usage"]["count"], 0)


if __name__ == "__main__":
    unittest.main()
