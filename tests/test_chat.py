import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from localdesk import chat
from localdesk.engine import Engine, legacy_task_command
from localdesk.server import DeskServer, RequestError


class ChatTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        tasks = {"tests": [sys.executable, "-c", "import sys; print('test failure'); sys.exit(7)"]}
        self.desk = DeskServer(Engine(self.root, tasks), self.root, tasks)
        self.addCleanup(self.desk.server_close)

    def api(self, route, **body):
        return self.desk.dispatch("/api/" + route, body)

    def start(self, question=""):
        opened = self.api("bridge/start", kind="web", question=question)
        self.bridge = opened["id"]
        return opened

    def call(self, route, **body):
        return self.api("bridge/" + route, bridge=self.bridge, **body)

    def history(self):
        return self.api("chat/history")

    def send(self, key, text):
        return self.api("chat/send", bridge=self.bridge, id=key, text=text)

    def tool(self, key, name, **args):
        return self.call("request", id=key, text=json.dumps({"tool": name, "args": args}))

    def connect(self):
        initial = self.start()
        self.call("answer", id=initial["question_id"], text="已了解工具说明。")

    def test_export_review_binds_the_complete_answer_even_after_disconnect(self):
        first = self.start("写总结")
        source = "# 总结\r\n| 项目 | 状态 |\r\n| --- | --- |\r\n| 蓝杉 | 完成 |\r\n"
        with patch.object(chat, "MAX_DISPLAY", 15):
            self.call("answer", id=first["question_id"], text=source)
        row = self.history()["messages"][-1]
        self.assertTrue(row["text_truncated"])
        self.call("answer", id="native-next", text="下一条回答")
        self.call("stop")
        ref = {"bridge": self.bridge, "id": row["id"]}
        self.assertEqual(self.api("exports/source", **ref)["text"], source)
        self.api("policy", mode="all")
        ticket = self.api("exports/markdown", **ref, path="reports/总结.md")
        target = self.root / "reports/总结.md"
        self.assertFalse(target.parent.exists())
        self.assertIn("+| 蓝杉 | 完成 |", ticket["detail"])
        self.api("execute", id=ticket["id"])
        self.assertEqual(target.read_bytes(), source.encode())
        with self.assertRaises(RequestError):
            self.api("exports/markdown", **ref, path="not-markdown.txt")
        with self.assertRaises(RequestError):
            self.api("exports/source", bridge=self.bridge, id=self.history()["messages"][0]["id"])
        self.start("新会话")
        with self.assertRaises(RequestError):
            self.api("exports/source", **ref)

    def test_export_never_substitutes_a_clipped_display_for_the_source(self):
        first = self.start("总结")
        with patch.object(chat, "MAX_DISPLAY", 8):
            self.call("answer", id=first["question_id"], text="第一段完整原文")
            ref = self.history()["messages"][-1]["id"]
            self.call("answer", id="second", text="第二段完整原文")
        with self.assertRaisesRegex(RequestError, "只保留了预览"):
            self.api("exports/markdown", bridge=self.bridge, id=ref, path="short.md")
        self.assertFalse((self.root / "short.md").exists())

    def test_hidden_handshake_and_first_question_use_actual_question_only(self):
        self.assertEqual(self.history()["state"], "disconnected")
        opened = self.start()
        self.assertTrue(opened["handshake"])
        self.call("activity", state="generating", id=opened["question_id"], text="已了解")
        self.assertEqual(self.history()["draft"], "")
        self.assertFalse(self.history()["can_send"])
        self.assertRaises(RequestError, self.send, "early", "question")
        self.call("answer", id=opened["question_id"], text="已了解。")
        self.assertEqual(self.history()["messages"], [])
        self.assertTrue(self.call("status")["can_send"])
        self.call("stop")
        opened = self.start("怎么运行？")
        self.assertFalse(opened["handshake"])
        self.assertEqual(self.history()["state"], "sending")
        self.assertEqual(self.history()["messages"][0]["state"], "queued")
        self.assertNotIn("outbound", self.call("status"))
        self.call("delivered", id=opened["question_id"])
        self.assertEqual(self.history()["messages"][0]["state"], "sent")
        self.assertEqual([m["text"] for m in self.history()["messages"]], ["怎么运行？"])
        self.call("answer", id=opened["question_id"], text="运行 python -m demo。")
        self.assertEqual([m["role"] for m in self.history()["messages"]], ["user", "assistant"])
        self.assertNotIn("工具 JSON", str(self.history()))

    def test_delivery_partial_final_and_stale_replays(self):
        self.connect()
        with ThreadPoolExecutor(4) as pool:
            accepted = list(pool.map(lambda _: self.send("q1", "请总结"), range(4)))
        self.assertTrue(all(x == {"ok": True, "id": "q1"} for x in accepted))
        outbound = self.call("status")["outbound"]
        self.assertEqual(outbound, {"id": "q1", "text": "请总结"})
        self.assertEqual(self.history()["messages"][0]["state"], "queued")
        self.assertRaises(RequestError, self.send, "q2", "another")
        self.assertRaises(RequestError, self.send, "q1", "changed")
        self.assertRaises(RequestError, self.call, "delivered", id="wrong")
        self.assertRaises(RequestError, self.call, "answer", id="q1", text="too soon")
        self.assertRaises(RequestError, self.tool, "t1", "list")
        self.call("activity", state="waiting_user", id="q1", text="请先处理草稿")
        self.assertEqual(self.history()["state"], "waiting_user")
        self.assertEqual(self.history()["draft"], "请先处理草稿")
        self.call("delivered", id="q1")
        self.call("delivered", id="q1")
        self.assertNotIn("outbound", self.call("status"))
        self.assertEqual(self.history()["state"], "generating")
        self.assertEqual(self.history()["draft"], "")
        self.call("activity", state="generating", id="q1", text="正在生成的句子")
        self.assertEqual(self.history()["draft"], "正在生成的句子")
        self.assertEqual(len(self.history()["messages"]), 1)
        self.assertRaises(RequestError, self.call, "answer", id="unrelated", text="too late")
        self.call("answer", id="q1", text="最终结论")
        final = self.history()
        self.assertTrue(final["can_send"])
        self.assertEqual(final["draft"], "")
        self.assertEqual([m["text"] for m in final["messages"]], ["请总结", "最终结论"])
        self.send("q2", "第二个问题")
        self.call("answer", id="q1", text="最终结论")
        self.call("activity", state="generating", id="q1", text="old")
        self.call("delivered", id="q1")
        next_outbound = self.call("status")["outbound"]
        self.assertEqual(next_outbound, {"id": "q2", "text": "第二个问题"})
        self.assertRaises(RequestError, self.call, "answer", id="q1", text="changed")

    def test_follow_up_is_queued_only_after_the_expected_answer(self):
        self.connect()
        self.call("answer", id="original", text="上一条命令")
        original = self.history()["messages"][-1]["id"]
        self.send("other", "来自另一标签页的问题")
        self.call("delivered", id="other")
        self.call("answer", id="other", text="另一问的回答")
        latest = self.history()
        follow_up = {"bridge": self.bridge, "id": "repeat", "text": "请重发命令", "after_message": original}
        with self.assertRaises(RequestError) as stale:
            self.api("chat/send", **follow_up)
        self.assertEqual(stale.exception.status, 409)
        self.assertEqual(self.history(), latest)
        self.assertNotIn("outbound", self.call("status"))

        follow_up["after_message"] = latest["messages"][-1]["id"]
        accepted = self.api("chat/send", **follow_up)
        self.assertEqual(accepted, {"ok": True, "id": "repeat"})
        self.call("delivered", id="repeat")
        self.call("answer", id="repeat", text="已重发。")
        completed = self.history()
        self.assertEqual(self.api("chat/send", **follow_up), accepted)
        self.assertEqual(self.history(), completed)
        self.assertNotIn("outbound", self.call("status"))
        self.call("stop")
        self.connect()
        with self.assertRaises(RequestError):
            self.api("chat/send", **follow_up)

    def test_tool_timeline_approval_result_and_delivery(self):
        opened = self.start("建立说明")
        first = self.tool("t1", "write", path="README.md", content="hello\n")
        self.assertEqual(self.history()["messages"][0]["state"], "sent")
        row = self.history()["messages"][-1]
        self.assertEqual((row["role"], row["state"], row["preview_id"]),
                         ("tool", "pending", first["preview"]["id"]))
        self.assertIn("+hello", row["detail"])
        self.assertEqual(self.history()["state"], "approval")
        self.assertRaises(RequestError, self.call, "answer", id=opened["question_id"], text="early")
        result = self.api("execute", id=row["preview_id"])
        after = self.history()["messages"][-1]
        self.assertEqual(row["id"], after["id"])
        self.assertNotIn("preview_id", after)
        self.assertEqual(after["state"], "executed")
        self.assertEqual(after["delivery"], "pending")
        self.assertEqual(json.loads(after["result"]), result)
        self.assertEqual(self.tool("t1", "write", path="README.md", content="hello\n")["state"], "done")
        self.assertEqual(len(self.history()["messages"]), 2)
        self.call("activity", state="waiting_user", text="Gemini 正在等待确认")
        self.assertEqual(self.history()["state"], "waiting_user")
        self.call("ack", id="t1")
        self.assertEqual(self.history()["messages"][-1]["delivery"], "delivered")
        self.assertEqual(self.history()["state"], "generating")
        self.call("answer", id=opened["question_id"], text="已建立 README.md。")
        self.assertEqual(self.history()["state"], "ready")

    def test_tool_failure_and_denial_keep_full_result_for_gemini(self):
        self.connect()
        held = self.tool("decline", "list")
        self.api("cancel", id=held["preview"]["id"])
        self.assertEqual(self.history()["messages"][-1]["state"], "cancelled")
        self.call("ack", id="decline")
        self.desk.ttl = 0
        self.tool("late", "list")
        self.assertEqual(self.history()["messages"][-1]["state"], "expired")
        self.call("ack", id="late")
        self.desk.ttl = 300
        self.api("policy", mode="all")
        command = legacy_task_command(self.desk.engine.tasks["tests"])
        ticket = self.tool("bad-exit", "command", command=command)
        if "preview" in ticket:
            self.api("execute", id=ticket["preview"]["id"])
        event = self.api("bridge/status", bridge=self.bridge)
        payload = json.loads(event["reply"])["result"]
        self.assertEqual(payload["exit_code"], 7)
        self.assertIn("test failure", payload["output"])
        self.assertEqual(self.history()["messages"][-1]["state"], "error")
        self.call("ack", id="bad-exit")
        with patch.object(self.desk.engine, "execute", return_value={"timed_out": True, "exit_code": 0}):
            ticket = self.tool("timeout", "command", command=command)
            if "preview" in ticket:
                self.api("execute", id=ticket["preview"]["id"])
        self.assertEqual(self.history()["messages"][-1]["state"], "error")

    def test_read_history_keeps_the_actual_page_cursor_and_valid_text(self):
        self.connect()
        self.api("policy", mode="read")
        (self.root / "records.txt").write_bytes(b"a" * 50000)
        opened = self.tool("page", "read", path="records.txt", offset_bytes=0)
        full = json.loads(opened["reply"])["result"]
        row = self.history()["messages"][-1]
        stored = json.loads(row["result"])["result"]
        self.assertTrue(row["result_truncated"])
        self.assertLess(len(stored["text"]), len(full["text"]))
        self.assertTrue(full["text"].startswith(stored["text"]))
        self.assertEqual(full["next_offset_bytes"], 32768)
        self.assertEqual(stored["next_offset_bytes"], full["next_offset_bytes"])

    def test_final_from_gemini_and_incremental_history(self):
        self.connect()
        self.call("activity", state="generating", id="native-1", text="尚未完成")
        self.assertFalse(self.history()["can_send"])
        self.call("answer", id="native-1", text="来自原聊天的最终回答")
        first = self.history()
        self.assertEqual([(m["role"], m["text"]) for m in first["messages"]],
                         [("assistant", "来自原聊天的最终回答")])
        self.call("answer", id="native-1", text="来自原聊天的最终回答")
        unchanged = self.api("chat/history", bridge=self.bridge, after=first["revision"])
        self.assertTrue(unchanged["unchanged"])
        self.assertRaises(RequestError, self.tool, "native-1", "list")
        self.assertRaises(RequestError, self.api, "chat/history", after=0)

    def test_list_history_keeps_empty_and_small_results(self):
        self.connect()
        self.api("policy", mode="read")
        folder = self.root / "notes"
        folder.mkdir()
        (folder / ".env").touch()
        for key, names in [("empty", []), ("small", ["sub", "记录.txt"])]:
            with self.subTest(key=key):
                if names:
                    (folder / "sub").mkdir()
                    (folder / "记录.txt").touch()
                event = self.tool(key, "list", path="notes")
                full = json.loads(event["reply"])["result"]
                self.assertEqual(full["path"], "notes")
                self.assertEqual([e["name"] for e in full["entries"]], names)
                row = self.history()["messages"][-1]
                self.assertFalse(row["result_truncated"])
                self.assertEqual(json.loads(row["result"]), {"result": full})
                self.call("ack", id=key)

    def test_batch_read_history_fits_escaped_text_without_dropping_other_files(self):
        self.connect()
        self.api("policy", mode="read")
        paths = [f"观测-{n}.txt" for n in range(8)]
        long = ('\x01"\\🪐' * 400)
        for path in paths[:-2]:
            (self.root / path).write_text(long, encoding="utf-8")
        (self.root / paths[-2]).write_text("短", encoding="utf-8")
        completed = self.tool("batch", "read", files=paths)
        result = json.loads(completed["reply"])["result"]
        self.assertEqual(result["tool"], "read")
        full = result["files"]
        self.assertEqual([f["text"] for f in full[:-2]], [long] * 6)
        row = self.history()["messages"][-1]
        self.assertTrue(row["result_truncated"])
        self.assertLessEqual(len(row["result"].encode()), chat.MAX_TOOL_RESULT)
        stored = json.loads(row["result"])["result"]
        self.assertEqual((stored["tool"], stored["file_count"]), ("read", 8))
        common = len(stored["files"][0]["text"])
        self.assertGreater(common, 0)
        self.assertLess(common, len(long))
        def prefix(length):
            return [dict(f, text=f["text"][:length]) if "text" in f else f for f in full]
        self.assertEqual(stored["files"], prefix(common))
        self.assertEqual(stored["files"][-2:], full[-2:])
        larger = {"result": {**stored, "files": prefix(common + 1)}}
        self.assertGreater(len(json.dumps(larger, separators=(",", ":"), ensure_ascii=False).encode()), chat.MAX_TOOL_RESULT)

    def test_batch_read_history_reports_omitted_rows_when_only_metadata_exceeds_budget(self):
        self.connect()
        self.api("policy", mode="read")
        paths = ["目录/" + ("测" * 30) + str(i) for i in range(8)]
        with patch.object(chat, "MAX_TOOL_RESULT", 600):
            completed = self.tool("metadata", "read", files=paths)
            full = json.loads(completed["reply"])["result"]["files"]
            row = self.history()["messages"][-1]
            self.assertTrue(row["result_truncated"])
            self.assertLessEqual(len(row["result"].encode()), chat.MAX_TOOL_RESULT)
            stored = json.loads(row["result"])["result"]
            kept = len(stored["files"])
            self.assertTrue(0 < kept < stored["file_count"] == len(full))
            self.assertEqual(stored["files"], full[:kept])
            larger = {"result": {**stored, "files": full[:kept + 1]}}
            self.assertGreater(len(json.dumps(larger, separators=(",", ":"), ensure_ascii=False).encode()), chat.MAX_TOOL_RESULT)

    def test_long_list_history_preserves_collected_count_scan_flag_and_whole_entries(self):
        self.connect()
        self.api("policy", mode="read")
        folder = self.root / "notes"
        folder.mkdir()
        for start, end, collected in [(0, 150, 150), (150, 201, 200)]:
            with self.subTest(total=end):
                for i in range(start, end):
                    (folder / (f"{i:03d}-" + "目录项" * 14 + ".txt")).touch()
                event = self.tool(str(end), "list", path="notes")
                full = json.loads(event["reply"])["result"]
                self.assertEqual(len(full["entries"]), collected)
                self.assertNotIn("entry_count", full)
                row = self.history()["messages"][-1]
                self.assertTrue(row["result_truncated"])
                self.assertLessEqual(len(row["result"].encode("utf-8")), chat.MAX_TOOL_RESULT)
                stored = json.loads(row["result"])["result"]
                self.assertEqual((stored["tool"], stored["path"], stored["entry_count"]),
                                 ("list", "notes", collected))
                self.assertEqual(stored["truncated"], full["truncated"])
                self.assertEqual(stored["truncated"], end > collected)
                length = len(stored["entries"])
                self.assertGreater(length, 0)
                self.assertLess(length, collected)
                self.assertEqual(stored["entries"], full["entries"][:length])
                longer = {**stored, "entries": full["entries"][:length + 1]}
                encoded = json.dumps({"result": longer}, ensure_ascii=False, separators=(",", ":"))
                self.assertGreater(len(encoded.encode("utf-8")), chat.MAX_TOOL_RESULT)
                self.call("ack", id=str(end))

    def test_command_preview_keeps_exit_and_valid_text_with_a_byte_limit(self):
        self.connect()
        self.api("policy", mode="all")
        # Newlines, backslashes, quotes and Unicode take different space on the wire.
        line = '潮位🌊\t"\\\n'
        output = line * 2000
        program = f"import sys; sys.stdout.buffer.write(bytes.fromhex('{line.encode().hex()}') * 2000); sys.exit(23)"
        self.desk.engine = Engine(self.root, {"long": [sys.executable, "-c", program]})
        ticket = self.tool("long-output", "command", command=legacy_task_command(self.desk.engine.tasks["long"]))
        self.api("execute", id=ticket["preview"]["id"])
        completed = self.api("bridge/status", bridge=self.bridge)
        self.assertEqual(json.loads(completed["reply"])["result"]["output"], output)
        row = self.history()["messages"][-1]
        self.assertTrue(row["result_truncated"])
        self.assertLessEqual(len(row["result"].encode()), chat.MAX_TOOL_RESULT)
        preview = json.loads(row["result"])["result"]
        self.assertEqual((preview["exit_code"], preview["timed_out"], preview["output_truncated"]),
                         (23, False, False))
        self.assertTrue(preview["output"].endswith(line))
        self.assertTrue(output.endswith(preview["output"]))
        self.assertLess(len(preview["output"]), len(output))
        self.call("ack", id="long-output")
        self.assertEqual(self.history()["messages"][-1]["result"], row["result"])

        timeout = {"exit_code": -9, "timed_out": True, "output_truncated": True, "output": output}
        with patch.object(self.desk.engine, "execute", return_value=timeout):
            ticket = self.tool("timeout-output", "command", command=legacy_task_command(self.desk.engine.tasks["long"]))
            self.api("execute", id=ticket["preview"]["id"])
            failed = self.api("bridge/status", bridge=self.bridge)
        self.assertEqual(json.loads(failed["reply"])["result"], {"tool": "command", **timeout})
        preview = json.loads(self.history()["messages"][-1]["result"])["result"]
        self.assertEqual((preview["exit_code"], preview["timed_out"], preview["output_truncated"]),
                         (-9, True, True))

    def test_stop_retains_last_history_and_does_not_accept_old_replies(self):
        self.connect()
        self.send("unseen", "queued")
        self.call("stop", reason="聊天标签页已关闭")
        history = self.history()
        self.assertEqual(history["state"], "error")
        self.assertTrue(history["bridge"]["stopped"])
        self.assertEqual(history["messages"][0]["state"], "unconfirmed")
        self.assertEqual(history["messages"][-1]["text"], history["error"])
        stale = self.bridge
        new = self.start("新问题")
        self.assertRaises(RequestError, self.api, "bridge/answer", bridge=stale, id="unseen", text="陈旧回复")
        self.assertEqual(self.history()["bridge"]["id"], new["id"])
        self.assertEqual([m["text"] for m in self.history()["messages"]], ["新问题"])
        current = self.tool("t", "list")
        self.call("stop")
        row = self.history()["messages"][-2]
        self.assertEqual(row["state"], "stopped")
        self.assertEqual(row["delivery"], "undelivered")
        self.assertNotIn("preview_id", row)
        self.assertRaises(RequestError, self.api, "execute", id=current["preview"]["id"])

    def test_first_question_delivery_requires_verified_mac_start_or_real_reply(self):
        def interrupted(*_args):
            raise RuntimeError("原聊天有草稿")
        with patch.object(sys, "platform", "darwin"):
            self.desk.on_bridge_start = interrupted
            with self.assertRaises(RequestError):
                self.api("bridge/start", kind="mac", question="请运行测试")
            row = self.history()["messages"][0]
            self.assertEqual(row["state"], "unconfirmed")
            self.desk.on_bridge_start = lambda *_: None
            opened = self.api("bridge/start", kind="mac", question="请运行测试")
            self.assertEqual(self.history()["messages"][0]["state"], "sent")
            self.api("bridge/stop", bridge=opened["id"])

        opened = self.start("question")
        self.call("answer", id=opened["question_id"], text="answer")
        self.assertEqual(self.history()["messages"][0]["state"], "sent")

    def test_history_and_details_are_bounded_without_evicted_replays(self):
        self.connect()
        with patch.object(chat, "MAX_MESSAGES", 3):
            for i in range(5):
                self.call("answer", id=str(i), text=f"result-{i}")
            self.call("answer", id="0", text="result-0")
            history = self.history()
            self.assertTrue(history["truncated"])
            self.assertEqual([r["text"] for r in history["messages"]], ["result-2", "result-3", "result-4"])
        big = "茶" * 40000
        self.call("answer", id="long", text=big)
        row = self.history()["messages"][-1]
        self.assertTrue(row["text_truncated"])
        self.assertLessEqual(len(row["text"].encode()), chat.MAX_DISPLAY)
        operation = self.tool("long-diff", "write", path="notes", content="x" * 12000)
        self.assertTrue(self.history()["messages"][-1]["detail_truncated"])
        self.assertGreater(len(operation["preview"]["detail"]), len(self.history()["messages"][-1]["detail"]))


if __name__ == "__main__":
    unittest.main()
