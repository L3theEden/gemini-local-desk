import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from localdesk.engine import Engine, legacy_task_command
from localdesk.protocol import CommandFormatError, parse_bridge_request, parse_request
from localdesk.server import DeskServer, RequestError


def request(name, **args):
    return json.dumps({"tool": name, "args": args})


class RelayTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        tasks = {"check": [sys.executable, "-I", "-c", "print('ready')"]}
        self.desk = DeskServer(Engine(self.root, tasks), self.root, tasks)
        self.addCleanup(self.desk.server_close)

    def api(self, route, **body):
        return self.desk.dispatch("/api/" + route, body)

    def start(self):
        return self.api("bridge/start", kind="web")["id"]

    def test_both_transports_share_opening_followup_and_pairing_guide(self):
        self.desk._mac_available = lambda: True
        self.desk.on_bridge_pair = lambda *_: None
        prompts = []
        for kind in ("mac", "web"):
            start = self.api("bridge/start", kind=kind, question="先确认项目")
            key = start["id"]
            self.api("bridge/answer", bridge=key, id=start["question_id"], text="已连接")
            self.api("chat/send", bridge=key, id="question", text="查看项目")
            outbound = self.api("bridge/status", bridge=key)["outbound"]
            self.assertEqual(outbound, {"id": "question", "text": "查看项目"})
            prompts.append(start["prompt"])
            self.api("bridge/stop", bridge=key)
        self.assertEqual(prompts[0], prompts[1])
        pair = self.api("bridge/pair/begin")
        for guide in (pair["prompt"], prompts[0]):
            self.assertNotIn("LOCALDESK_COMMAND_V1", guide)
            self.assertIn('"tool":"tool_help"', guide)
            self.assertIn('"tool":"command"', guide)
        self.assertRegex(pair["prompt"].splitlines()[-1], r"^GLD-[A-F0-9]{24}$")

    def test_tool_help_returns_static_data_without_files_or_an_approval_ticket(self):
        with patch.object(self.desk.engine, "preview", side_effect=AssertionError("engine preview called")), \
                patch.object(self.desk.engine, "execute", side_effect=AssertionError("engine execute called")):
            key = self.start()
            manual = self.api("preview", text=request("tool_help", tool="ask_user"))["result"]
            self.assertEqual(manual["tool"], "tool_help")
            self.assertIn("questions", json.dumps(manual, ensure_ascii=False))
            done = self.send(key, "show-help", "tool_help", tool="ask_user")
            self.assertEqual(done["state"], "done")
            self.assertEqual(json.loads(done["reply"])["result"], manual)
            self.assertFalse(self.desk.pending)
            self.api("bridge/ack", bridge=key, id="show-help")
            bad = self.send(key, "bad-help", "tool_help", tool="unsupported-tool")
            self.assertEqual(bad["state"], "done")
            result = json.loads(bad["reply"])["result"]
            self.assertEqual(result["code"], "tool_preview_error")
            self.assertIs(result["executed"], False)
            self.api("bridge/ack", bridge=key, id="bad-help")
            self.assertEqual(self.api("bridge/status", bridge=key)["state"], "idle")
        pending = self.send(key, "command-after-help", "command", command="echo approved")
        self.assertEqual(pending["state"], "pending")
        self.assertEqual(pending["preview"]["tool"], "command")

    def test_format_feedback_is_idempotent_bounded_and_leaves_approval_intact(self):
        opening = self.api("bridge/start", kind="web", question="保存摘要")
        key = opening["id"]
        raw = '{"tool":"write","args":{"path":"summary.md","content":"test",}}'
        for attempt in ("bad-1", "bad-2"):
            verdict = self.api("bridge/classify", bridge=key, text=raw)
            self.assertEqual((verdict["kind"], verdict["tool"], verdict["retry"]), ("tool_error", "write", True))
            body = dict(bridge=key, id=attempt, text=raw)
            received = self.api("bridge/request", **body)
            self.assertEqual(self.api("bridge/request", **body), received)
            self.assertEqual(received["state"], "done")
            result = json.loads(received["reply"])["result"]
            self.assertEqual(result, {"tool":"write", "error":verdict["error"], "code":"invalid_tool_request", "executed":False})
            row = self.api("chat/history")["messages"][-1]
            self.assertEqual((row["role"], row["tool_error"], row["raw_request"]), ("tool", result["error"], raw))
            self.assertEqual(self.api("exports/source", bridge=key, id=row["id"])["text"], raw)
            self.assertFalse(self.desk.pending)
            self.assertFalse((self.root / "summary.md").exists())
            self.api("bridge/ack", bridge=key, id=attempt)
        self.assertFalse(self.api("bridge/classify", bridge=key, text=raw)["retry"])
        with self.assertRaisesRegex(RequestError, "两次"):
            self.api("bridge/request", bridge=key, id="over-limit", text=raw)
        self.api("bridge/answer", bridge=key, id=opening["question_id"], text=raw, tool_candidate=True)
        row = self.api("chat/history")["messages"][-1]
        self.assertEqual((row["role"], row["tool_name"], row["text"]), ("assistant", "write", raw))
        self.assertIn("tool_error", row)
        self.api("chat/send", bridge=key, id="manual-retry", text="请修正上一条请求", after_message=row["id"])
        self.api("bridge/delivered", bridge=key, id="manual-retry")
        self.assertTrue(self.api("bridge/classify", bridge=key, text=raw)["retry"])
        ticket = self.send(key, "corrected", "write", path="summary.md", content="test")["preview"]["id"]
        self.assertFalse((self.root / "summary.md").exists())
        self.api("execute", id=ticket)
        self.assertEqual((self.root / "summary.md").read_text(), "test")
        with self.assertRaises(RequestError):
            self.api("execute", id=ticket)

    def test_preview_failures_for_all_tools_return_reasons_without_execution(self):
        key = self.start()
        self.api("policy", mode="all")
        for tool in ("context", "list", "search", "read", "edit",
                     "mkdir", "write", "ask_user", "run", "command", "tool_help", "unknown_tool"):
            with self.subTest(tool=tool):
                raw = request(tool, unsupported_field=True)
                reply = self.api("bridge/request", bridge=key, id=tool, text=raw)
                result = json.loads(reply["reply"])["result"]
                self.assertEqual((reply["state"], result["tool"], result["executed"]), ("done", tool, False))
                self.assertIn(result["code"], {"tool_preview_error", "invalid_tool_request"})
                self.assertTrue(result["error"])
                self.assertEqual(self.api("chat/history")["messages"][-1]["raw_request"], raw)
                self.assertFalse(self.desk.pending)
                self.api("bridge/ack", bridge=key, id=tool)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_removed_tools_never_preview_or_execute_on_either_transport(self):
        self.desk._mac_available = lambda: True
        for kind in ("mac", "web"):
            key = self.api("bridge/start", kind=kind)["id"]
            self.api("policy", mode="all")
            with patch.object(self.desk.engine, "execute", side_effect=AssertionError("unexpected execution")):
                for tool, args in (("find", {"pattern": "*"}), ("grep", {"query": "example"}),
                                   ("read_many", {"files": ["example.txt"]})):
                    with self.subTest(transport=kind, tool=tool):
                        raw = request(tool, **args)
                        with self.assertRaisesRegex(ValueError, "未知工具"):
                            self.api("preview", text=raw)
                        reply = self.send(key, tool, tool, **args)
                        result = json.loads(reply["reply"])["result"]
                        self.assertEqual(reply["state"], "done")
                        self.assertIs(result["executed"], False)
                        self.assertIn("未知工具", result["error"])
                        self.assertFalse(self.desk.pending)
                        self.api("bridge/ack", bridge=key, id=tool)
            self.api("bridge/stop", bridge=key)

    def test_malformed_unicode_round_trips_in_feedback_and_final_diagnostic(self):
        opening = self.api("bridge/start", kind="web", question="校验工具原文")
        key = opening["id"]
        raw = '{"tool":"write","args":{"path":"note","content":"' + chr(0xD800) + '"}}'
        for attempt in ("one", "two"):
            feedback = self.api("bridge/request", bridge=key, id=attempt, text=raw)
            result = json.loads(feedback["reply"])["result"]
            self.assertFalse(result["executed"])
            self.assertIn("U+D800", result["error"])
            row = self.api("chat/history")["messages"][-1]
            self.assertEqual(self.api("exports/source", bridge=key, id=row["id"])["text"], raw)
            self.api("bridge/ack", bridge=key, id=attempt)
        self.api("bridge/answer", bridge=key, id=opening["question_id"], text=raw, tool_candidate=True)
        row = self.api("chat/history")["messages"][-1]
        self.assertEqual(row["text"], raw)
        self.assertFalse((self.root / "note").exists())

    def test_only_the_next_reply_can_echo_a_delivered_command_shaped_tool_result(self):
        cmd = "echo fixture-only  "
        line_message = 'LOCALDESK_COMMAND_V1\n{"cwd":".","timeout_seconds":60}\n' + cmd
        equivalent = request("command", command=cmd, cwd=".", timeout_seconds=60)
        (self.root / "sample.txt").write_bytes((line_message + "\n").encode())
        for tool, args in (
            ("read", {"path": "sample.txt"}),
            ("read", {"files": [{"path": "sample.txt"}]}),
            ("command", {"command": "type sample.txt" if sys.platform == "win32" else "cat sample.txt"}),
        ):
            with self.subTest(tool=tool):
                start = self.api("bridge/start", kind="web", question="读取样例并展示结果")
                key = start["id"]
                message = self.api("bridge/request", bridge=key, id="source", text=request(tool, **args))
                self.api("execute", id=message["preview"]["id"])
                classify = lambda text: self.api("bridge/classify", bridge=key, text=text)["kind"]
                self.assertEqual(classify(equivalent), "request")  # The result hasn't been acknowledged yet.
                self.api("bridge/ack", bridge=key, id="source")
                self.assertEqual(classify(line_message), "answer")
                self.assertEqual(classify("```json\n" + equivalent + "\n```"), "answer")
                self.assertEqual(classify(request("command", command=cmd.rstrip(), cwd=".", timeout_seconds=60)), "request")
                self.assertEqual(classify(request("command", command=cmd, cwd="src", timeout_seconds=60)), "request")
                self.assertEqual(classify(request("command", command=cmd, cwd=".", timeout_seconds=61)), "request")
                with self.assertRaisesRegex(RequestError, "回显"):
                    self.api("bridge/request", bridge=key, id="echoed", text=equivalent)
                self.assertEqual(self.api("bridge/status", bridge=key)["state"], "idle")
                self.api("bridge/answer", bridge=key, id=start["question_id"], text=equivalent)
                row = self.api("chat/history")["messages"][-1]
                self.assertEqual((row["role"], row["text"]), ("assistant", equivalent))
                self.assertNotIn("command_error", row)
                self.api("chat/send", bridge=key, id="new-question", text="现在执行这条命令")
                self.api("bridge/delivered", bridge=key, id="new-question")
                self.api("bridge/ack", bridge=key, id="source")  # Replaying an old ACK cannot reactivate the guard.
                self.assertEqual(classify(equivalent), "request")
                pending = self.api("bridge/request", bridge=key, id="fresh", text=equivalent)
                self.assertEqual(pending["preview"]["tool"], "command")
                self.api("bridge/stop", bridge=key)

    def test_passages_in_tool_output_do_not_taint_independent_commands(self):
        wire = "LOCALDESK_COMMAND_V1\n{}\necho independently requested"
        (self.root / "sample.txt").write_text("示例资料\n" + wire + "\n", encoding="utf-8")
        key = self.start()
        found = self.api("bridge/request", bridge=key, id="file", text=request("read", path="sample.txt"))
        self.api("execute", id=found["preview"]["id"])
        self.api("bridge/ack", bridge=key, id="file")
        self.assertEqual(self.api("bridge/classify", bridge=key, text=wire), {"kind": "request"})

    def test_app_request_with_escaped_trailing_space_still_needs_approval(self):
        command = "git status -s && git branch --show-current && git rev-parse HEAD"
        raw = request("command", command=command, cwd=".")
        self.api("policy", mode="all")
        model = self.api("bridge/request", bridge=self.start(), id="git", text=raw + "&#x20;")
        self.assertEqual(model["state"], "pending")
        self.assertTrue(model["preview"]["detail"].endswith(command))
        manual = self.api("preview", text=raw + "&#x20;")
        self.assertEqual(manual["detail"], model["preview"]["detail"])
        payload = {"tool": "write", "args": {"path": "file.md", "content": "x &amp; &#x20;"}}
        for parse in (parse_request, parse_bridge_request):
            self.assertEqual(parse("```json\n" + json.dumps(payload) + "\n``` &nbsp; &#32;"), payload)
            for extra in [" + explanation", "<br>", " " + raw, "&#x20; and more"]:
                with self.assertRaises(ValueError):
                    parse(raw + extra)

    def test_only_explicit_command_wire_values_can_be_reviewed(self):
        cmd = 'echo "a b" && echo "结束"'
        raw = '{"tool":"command","args":{"command":"' + cmd + '","timeout_seconds":90,"cwd":"."}}'
        expected = {"tool": "command", "args": {"command": cmd, "timeout_seconds": 90, "cwd": "."}}
        line_message = 'LOCALDESK_COMMAND_V1\n{"timeout_seconds":90,"cwd":"."}\n' + cmd
        for parse in (parse_request, parse_bridge_request):
            for text in (raw, raw.replace(',"args"', ',\n  "args"'), "```json\n" + raw + "\n```&#x20;"):
                with self.assertRaises(CommandFormatError):
                    parse(text)
            self.assertEqual(parse(json.dumps(expected)), expected)
            self.assertEqual(parse(line_message), expected)
            # Fully valid JSON can contain backslashes, embedded JSON or different key orders.
            clean = {"args": {"command": r'echo "{\"key\":1}"', "cwd": "."}, "tool": "command"}
            self.assertEqual(parse(json.dumps(clean)), clean)
        for malformed in (
                raw.replace('"a b"', '"a b'), raw.replace("a b", r"a\b"), raw.replace("a b", "{a}"),
                raw.replace("a b", "[a]"), raw.replace("a b", "a\nb"), raw.replace("a b", "a" * 4096),
                raw.replace("a b", "a\u202eb"), raw.replace(',"timeout_seconds"', '"timeout_seconds"'),
                raw.replace('"timeout_seconds":90', '"timeout_seconds":true'),
                raw.replace('"cwd":"."', '"cwd":"bad "path""'), raw.replace('"cwd":"."', '"cwd":2'),
                raw.replace('"cwd":"."', '"cwd":".","cwd":"."'), raw.replace('"cwd":"."', '"other":1'),
                raw.replace('"tool":"command"', '"tool":"write"'), raw + raw, raw + " 这是示例",
                "说明\n```json\n" + raw + "\n```", json.dumps({"result": raw})):
            with self.subTest(text=malformed[:100]), self.assertRaises(ValueError):
                parse_bridge_request(malformed)
        bridge = self.start()
        self.api("policy", mode="all")
        preview = self.api("bridge/request", bridge=bridge, id="q", text=line_message)["preview"]
        self.assertEqual(preview["detail"].split("\n\n")[-1], cmd)
        self.assertEqual(self.api("bridge/request", bridge=bridge, id="q", text=line_message)["preview"]["id"], preview["id"])
        self.api("cancel", id=preview["id"])
        reply = self.api("bridge/status", bridge=bridge)["reply"]
        self.assertTrue(json.loads(reply)["result"]["cancelled"])
        with self.assertRaises(RequestError):
            self.api("execute", id=preview["id"])

    def test_pairing_after_restart_verifies_once_and_never_replays_old_tools(self):
        self.desk._mac_available = lambda: True
        attempts = []
        def verify(*args):
            attempts.append(args)
            if len(attempts) == 1:
                raise ValueError("等待 App 回复")
        self.desk.on_bridge_pair = verify
        p = self.api("bridge/pair/begin")
        self.assertTrue(0 < p["expires_in"] <= 600)
        self.assertEqual(self.api("bridge/pair/begin")["id"], p["id"])
        self.assertNotIn(p["id"], p["prompt"])
        with self.assertRaisesRegex(RequestError, "等待 App 回复"):
            self.api("bridge/pair/finish", id=p["id"])
        self.assertIsNone(self.desk.bridge)
        with ThreadPoolExecutor(2) as pool:
            result, duplicate = list(pool.map(lambda _: self.api("bridge/pair/finish", id=p["id"]), range(2)))
        self.assertEqual(result, duplicate)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[-1], (result["id"], p["prompt"], p["prompt"].splitlines()[-1]))
        self.assertTrue(self.api("chat/history")["can_send"])
        self.assertFalse(self.desk.pending)
        self.assertRaises(RequestError, self.api, "bridge/pair/begin")
        old_key = self.send(result["id"], "past", "command", command="echo old")["preview"]["id"]
        self.api("bridge/stop", bridge=result["id"])
        newer = self.api("bridge/pair/begin")
        self.assertNotEqual(p["id"], newer["id"])
        self.assertRaises(RequestError, self.api, "bridge/pair/finish", id=p["id"])
        self.api("bridge/pair/finish", id=newer["id"])
        history = self.api("chat/history")
        self.assertTrue(history["can_send"])
        self.assertEqual([m["state"] for m in history["messages"] if m["role"] == "tool"], ["stopped"])
        self.assertRaises(RequestError, self.api, "execute", id=old_key)

    def test_pairing_expires_and_is_invalidated_by_a_new_connection(self):
        self.desk._mac_available = lambda: True
        self.desk.on_bridge_pair = lambda *_: self.fail("expired or superseded verification")
        with patch("localdesk.server.time.monotonic", return_value=10):
            first = self.api("bridge/pair/begin")
            old = self.api("bridge/pair/begin", replace=first["id"])
            self.assertNotEqual(first["prompt"], old["prompt"])
            self.assertEqual(self.api("bridge/pair/begin", replace=first["id"]), old)
            self.assertRaises(RequestError, self.api, "bridge/pair/finish", id=first["id"])
        with patch("localdesk.server.time.monotonic", return_value=610):
            with self.assertRaises(RequestError) as expired:
                self.api("bridge/pair/finish", id=old["id"])
            self.assertEqual(expired.exception.status, 410)
            fresh = self.api("bridge/pair/begin")
        self.assertNotEqual(old["prompt"], fresh["prompt"])
        bridge = self.start()
        self.api("bridge/stop", bridge=bridge)
        with self.assertRaises(RequestError):
            self.api("bridge/pair/finish", id=fresh["id"])

    def test_each_temporary_command_needs_its_own_approval_in_every_mode(self):
        marker = self.root / "approved.txt"
        cmd = "echo accepted>>approved.txt"
        for mode in ("ask", "read", "write", "all"):
            with self.subTest(mode=mode):
                self.api("policy", mode=mode)
                bridge = self.start()
                rejected = self.send(bridge, "reject", "command", command=cmd)
                self.assertIn(cmd, rejected["preview"]["detail"])
                self.assertFalse(marker.exists())
                self.api("cancel", id=rejected["preview"]["id"])
                self.assertFalse(marker.exists())
                self.assertRaises(RequestError, self.api, "execute", id=rejected["preview"]["id"])
                self.api("bridge/ack", bridge=bridge, id="reject")
                proposal = self.send(bridge, "confirm", "command", command=cmd)
                key = proposal["preview"]["id"]
                self.assertNotEqual(key, rejected["preview"]["id"])
                self.assertRaises(RequestError, self.api, "execute", id=key, command="echo changed")
                self.assertEqual(self.api("execute", id=key)["result"]["exit_code"], 0)
                self.assertRaises(RequestError, self.api, "execute", id=key)
                self.assertEqual(marker.read_text().strip(), "accepted")
                self.api("bridge/stop", bridge=bridge)
                marker.unlink()

    def test_manual_cancel_and_concurrent_receipts_are_bound_to_approved_ticket(self):
        self.api("policy", mode="all")
        def preview():
            return self.api("preview", text=request("command", command="echo example"))["id"]
        one, two = preview(), preview()
        started = threading.Event()

        def execute(plan, *, cancel_event):
            started.set()
            self.assertTrue(cancel_event.wait(4))
            return {"cancelled": True, "timed_out": False, "exit_code": None, "output": "before stop"}

        with patch.object(self.desk.engine, "execute", side_effect=execute), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.api, "execute", id=one)
            self.assertTrue(started.wait(3))
            self.assertEqual(self.api("overview")["command"], {"id": one, "stopping": False})
            self.assertEqual(self.api("command/result", id=one), {"state":"running"})
            self.assertRaises(RequestError, self.api, "execute", id=two)
            self.assertRaises(RequestError, self.api, "command/stop", id=two)
            self.assertRaises(RequestError, self.api, "execute", id=one)
            self.api("command/stop", id=one)
            result = future.result(4)["result"]
        self.assertTrue(result["cancelled"])
        self.assertEqual(self.api("command/result", id=one), {"state":"done", "result":result})
        self.assertIsNone(self.api("overview")["command"])
        self.assertRaises(RequestError, self.api, "command/stop", id=one)
        self.assertTrue(self.api("cancel", id=two)["result"]["cancelled"])

    def send(self, bridge, message, name, **args):
        return self.api("bridge/request", bridge=bridge, id=message, text=request(name, **args))

    def test_interrupted_command_saves_local_receipt_only_in_original_session(self):
        old = self.start()
        original = self.desk.bridge
        ticket = self.send(old, "one", "command", command="echo first")["preview"]["id"]
        started, resume = threading.Event(), threading.Event()

        def execute(plan, *, cancel_event):
            started.set()
            self.assertTrue(cancel_event.wait(3))
            self.assertTrue(resume.wait(3))
            return {"cancelled": True, "exit_code": None, "output": "first session output"}

        with patch.object(self.desk.engine, "execute", side_effect=execute), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.api, "execute", id=ticket)
            try:
                self.assertTrue(started.wait(3))
                self.api("bridge/stop", bridge=old)
                new = self.start()
            finally:
                resume.set()
            self.assertRaises(RequestError, future.result, 4)
        row, = (r for r in original.chat.messages if r["role"] == "tool")
        self.assertEqual((row["state"], row["delivery"]), ("interrupted", "undelivered"))
        self.assertEqual(json.loads(row["result"])["result"]["output"], "first session output")
        self.assertNotIn("reply", self.api("bridge/status", bridge=new))
        self.assertFalse(any(r["role"] == "tool" for r in self.api("chat/history")["messages"]))
        self.assertRaises(RequestError, self.api, "command/result", id=ticket)
        self.assertRaises(RequestError, self.api, "command/stop", id=ticket)

    def test_first_question_uses_current_project_under_each_policy(self):
        question = "介绍下这个项目是做什么的？"
        readme = self.root / "README.md"
        for mode in ("ask", "read", "write", "all"):
            with self.subTest(mode=mode):
                fact = f"晚星观测站 {mode} 负责统计观测时长"
                readme.write_text(fact, encoding="utf-8")
                self.api("policy", mode=mode)
                session = self.api("session")
                self.assertNotIn(fact, session["prompt"])
                transport = []
                self.desk.on_bridge_start = lambda kind, key, prompt: transport.append(prompt)
                opened = self.api("bridge/start", kind="web", question=question)
                prompt = opened["prompt"]
                self.assertEqual(transport, [prompt])
                self.assertTrue(prompt.endswith(question))
                self.assertNotIn(str(self.root), prompt)
                key = opened["id"]
                if mode == "ask":
                    self.assertNotIn(fact, prompt)
                    pending = self.send(key, "first", "context")
                    self.assertNotIn(fact, json.dumps(pending, ensure_ascii=False))
                    self.api("execute", id=pending["preview"]["id"])
                    reply = self.api("bridge/status", bridge=key)["reply"]
                    self.assertEqual(json.loads(reply)["result"]["readme"]["text"], fact)
                else:
                    self.assertIn(fact, prompt)
                    self.assertIn('"path":"README.md"', prompt)
                self.assertNotIn(fact, json.dumps(self.api("overview"), ensure_ascii=False))
                self.api("bridge/stop", bridge=key)

    def test_connect_then_ask_does_not_collect_files_in_ask_mode(self):
        with patch.object(self.desk.engine, "execute", wraps=self.desk.engine.execute) as execute:
            key = self.start()
            denied = self.send(key, "context", "context")
            self.api("cancel", id=denied["preview"]["id"])
            execute.assert_not_called()
        self.assertTrue(json.loads(self.api("bridge/status", bridge=key)["reply"])["result"]["cancelled"])
        self.api("bridge/stop", bridge=key)
        self.api("policy", mode="read")
        (self.root / "README.md").write_text("柑橘样本分拣", encoding="utf-8")
        opening = self.api("bridge/start", kind="web")
        self.assertIn("柑橘样本分拣", opening["prompt"])
        self.assertNotIn("用户的第一个问题", opening["prompt"])

    def test_first_question_validation_happens_before_connecting(self):
        for bad in (None, ["a"], "a" * 2001, "a\x00b", "\ud800"):
            with self.assertRaises(RequestError):
                self.api("bridge/start", kind="web", question=bad)
            self.assertIsNone(self.api("session")["bridge"])
        with self.assertRaises(RequestError):
            self.api("bridge/start", kind="web", question="可以吗", extra=True)
        question = "  " + "🌳" * 1996 + "  "
        opened = self.api("bridge/start", kind="web", question=question)
        self.assertTrue(opened["prompt"].endswith(question))
        self.assertEqual(self.api("chat/history")["messages"][0]["text"], question)

    def test_manual_modes_and_nonretroactive_policy(self):
        self.assertEqual(self.api("session")["mode"], "ask")
        old = self.api("preview", text=request("write", path="a", content="new"))
        self.assertEqual(old["source"], "manual")
        self.api("policy", mode="read")
        self.assertIn("result", self.api("preview", text=request("list")))
        second = self.api("preview", text=request("write", path="b", content="second"))
        self.api("policy", mode="write")
        self.assertFalse((self.root / "a").exists())
        self.assertFalse((self.root / "b").exists())
        auto = self.api("preview", text=request("write", path="c", content="auto"))
        self.assertEqual(auto["result"]["bytes_written"], 4)
        command = legacy_task_command(self.desk.engine.tasks["check"])
        pending = self.api("preview", text=request("command", command=command))
        self.assertIn("id", pending)
        self.api("policy", mode="all")
        result = self.api("execute", id=pending["id"])
        self.assertEqual(result["result"]["output"].strip(), "ready")
        self.api("execute", id=old["id"])
        self.api("cancel", id=second["id"])
        self.assertTrue((self.root / "a").exists())
        with self.assertRaises(ValueError):
            self.api("preview", text=request("run", task="x"))
        with self.assertRaises(RequestError):
            self.api("policy", mode=["all"])

    def test_approval_return_ack_and_replay(self):
        bridge = self.start()
        self.assertEqual(self.api("session")["bridge"], {"id": bridge, "kind": "web"})
        with self.assertRaises(RequestError):
            self.start()
        text = request("write", path="foo.txt", content="42")
        body = {"bridge": bridge, "id": "msg-1", "text": text}
        first = self.api("bridge/request", **body)
        self.assertEqual(first, self.api("bridge/request", **body))
        self.assertEqual(first["preview"]["source"], "web")
        self.assertFalse((self.root / "foo.txt").exists())
        with self.assertRaises(RequestError):
            self.send(bridge, "msg-1", "list")
        with self.assertRaises(RequestError):
            self.send(bridge, "msg-2", "list")
        with self.assertRaises(RequestError):
            self.api("bridge/ack", bridge=bridge, id="msg-1")
        self.api("policy", mode="all")
        self.assertEqual(self.api("bridge/status", bridge=bridge)["state"], "pending")
        approved = self.api("execute", id=first["preview"]["id"])
        completed = self.api("bridge/request", **body)
        self.assertEqual(json.loads(completed["reply"]), approved)
        with self.assertRaises(RequestError):
            self.api("execute", id=first["preview"]["id"])
        summary = self.api("overview")
        self.assertNotIn("prompt", summary)
        self.assertNotIn("reply", summary["bridge"]["status"])
        self.assertEqual(summary["bridge"]["status"]["last"]["outcome"], "executed")
        self.api("bridge/ack", bridge=bridge, id="msg-1")
        self.api("bridge/ack", bridge=bridge, id="msg-1")
        self.assertEqual(self.api("bridge/status", bridge=bridge)["state"], "idle")
        self.assertRaises(RequestError, self.api, "bridge/request", **body)
        self.assertEqual(self.send(bridge, "msg-2", "read", path="foo.txt")["state"], "done")
        self.api("bridge/ack", bridge=bridge, id="msg-1")
        self.assertEqual(self.api("bridge/status", bridge=bridge)["id"], "msg-2")

    def test_cancellation_expiry_and_failed_tool_become_replies(self):
        bridge = self.start()
        first = self.send(bridge, "first", "list")
        self.api("cancel", id=first["preview"]["id"])
        status = self.api("bridge/status", bridge=bridge)
        self.assertTrue(json.loads(status["reply"])["result"]["cancelled"])
        self.api("bridge/ack", bridge=bridge, id="first")
        self.desk.ttl = 0
        expired = self.send(bridge, "second", "list")
        with self.assertRaises(RequestError):
            self.api("execute", id=expired["preview"]["id"])
        self.assertEqual(self.api("bridge/status", bridge=bridge)["last"]["outcome"], "expired")
        self.api("bridge/ack", bridge=bridge, id="second")
        bad = self.send(bridge, "third", "run", task="missing")
        self.assertIn("error", json.loads(bad["reply"])["result"])
        self.api("bridge/ack", bridge=bridge, id="third")

        self.desk.ttl = 300
        file = self.root / "conflict.txt"
        file.write_text("old")
        conflict = self.send(bridge, "fourth", "write", path=file.name, content="approved")
        file.write_text("user edit")
        outcome = self.api("execute", id=conflict["preview"]["id"])
        self.assertIn("error", outcome["result"])
        self.assertEqual(json.loads(self.api("bridge/status", bridge=bridge)["reply"]), outcome)
        self.assertEqual(file.read_text(), "user edit")

    def test_stop_revokes_only_that_bridge_and_bounds_replay_history(self):
        manual = self.api("preview", text=request("list"))["id"]
        prior = self.start()
        ticket = self.send(prior, "a", "list")["preview"]["id"]
        self.api("bridge/stop", bridge=prior)
        self.assertEqual(self.api("bridge/status", bridge=prior)["state"], "stopped")
        with self.assertRaises(RequestError):
            self.api("execute", id=ticket)
        self.assertIn("result", self.api("execute", id=manual))
        bridge = self.start()
        self.desk.bridge.max_turns = 1
        self.api("policy", mode="read")
        result = self.send(bridge, "a", "list")
        self.assertEqual(result, self.send(bridge, "a", "list"))
        self.api("bridge/ack", bridge=bridge, id="a")
        with self.assertRaises(RequestError) as full:
            self.send(bridge, "b", "list")
        self.assertEqual(full.exception.status, 429)
        with self.assertRaises(RequestError):
            self.send(prior, "stale", "list")
        self.desk.fail_bridge(prior, "late error")
        self.assertIsNone(self.api("overview")["bridge_error"])
        self.assertEqual(self.api("overview")["bridge"]["id"], bridge)

    def test_automatic_transport_requires_standalone_request(self):
        bridge = self.start()
        self.api("policy", mode="all")
        text = "这是一个示例：\n```json\n" + request("write", path="example", content="data") + "\n```"
        with self.assertRaises(ValueError):
            self.api("bridge/request", bridge=bridge, id="sample", text=text)
        self.assertFalse((self.root / "example").exists())
        self.assertEqual(self.api("bridge/status", bridge=bridge)["state"], "idle")
        self.assertIn("result", self.api("preview", text=text))

    def test_tool_failure_keeps_bridge_recoverable(self):
        bridge = self.start()
        self.api("policy", mode="read")
        with patch.object(self.desk.engine, "execute", side_effect=RuntimeError("internal detail")):
            reply = self.send(bridge, "broken", "list")
        self.assertEqual(reply["state"], "done")
        self.assertNotIn("internal detail", reply["reply"])
        self.assertIn("error", json.loads(reply["reply"])["result"])
        self.api("bridge/ack", bridge=bridge, id="broken")
        good = self.send(bridge, "later", "list")
        self.assertIn("entries", json.loads(good["reply"])["result"])

    def test_queued_and_in_flight_operations_do_not_reply_after_stop(self):
        self.api("policy", mode="all")
        bridge = self.start()
        # An accepted operation waiting behind another command cannot start after stop.
        with ThreadPoolExecutor(1) as pool:
            with self.desk.execution_lock:
                future = pool.submit(self.send, bridge, "x", "write", path="x", content="x")
                deadline = time.monotonic() + 3
                while not self.api("bridge/status", bridge=bridge).get("running"):
                    if time.monotonic() > deadline:
                        self.fail("operation was not queued")
                    time.sleep(0.01)
                self.api("bridge/stop", bridge=bridge)
            self.assertRaises(RequestError, future.result)
        self.assertFalse((self.root / "x").exists())

        bridge = self.start()
        started, resume = threading.Event(), threading.Event()

        def running(_state):
            started.set()
            resume.wait(3)
            return {"private": "old result"}

        with patch.object(self.desk.engine, "execute", side_effect=running), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.send, bridge, "y", "list")
            self.assertTrue(started.wait(3))
            try:
                replay = self.send(bridge, "y", "list")
                self.assertTrue(replay["running"])
                self.api("bridge/stop", bridge=bridge)
                new = self.start()
            finally:
                resume.set()
            self.assertRaises(RequestError, future.result)
        status = self.api("bridge/status", bridge=new)
        self.assertEqual(status["state"], "idle")
        self.assertNotIn("reply", status)

    def test_callbacks_diagnostics_and_mac_availability(self):
        self.assertFalse(self.api("session")["mac_available"])
        stops = []
        self.desk.on_bridge_stop = lambda kind, key: stops.append((kind, key))

        def start(kind, key, prompt):
            self.assertIn("list", prompt)
            self.assertEqual(self.api("bridge/status", bridge=key)["kind"], kind)
            raise RuntimeError("无法定位应用窗口")

        with patch.object(sys, "platform", "darwin"):
            self.desk.on_bridge_start = start
            self.assertTrue(self.api("session")["mac_available"])
            with self.assertRaises(RequestError):
                self.api("bridge/start", kind="mac")
            self.assertEqual(self.api("overview")["bridge_error"], "无法定位应用窗口")
            self.assertIsNone(self.api("session")["bridge"])
            self.assertEqual(stops[0][0], "mac")
            self.desk.on_bridge_start = lambda *_: None
            live = self.api("bridge/start", kind="mac")["id"]
            self.assertIsNone(self.api("session")["bridge_error"])
            old = self.send(live, "read", "list")["preview"]["id"]
            self.desk.fail_bridge(live, "聊天窗口已关闭")
            self.assertEqual(self.api("overview")["bridge_error"], "聊天窗口已关闭")
            self.assertRaises(RequestError, self.api, "execute", id=old)
            self.assertEqual(stops[-1], ("mac", live))

    def test_resume_preserves_history_and_never_revives_old_requests(self):
        self.desk.on_bridge_start = lambda *_: None
        with patch.object(sys, "platform", "darwin"):
            opening = self.api("bridge/start", kind="mac", question="总结")
        old = opening["id"]
        self.api("bridge/answer", bridge=old, id=opening["question_id"], text="第一条总结")
        row = self.api("chat/history")["messages"][-1]["id"]
        pending = self.send(old, "obsolete", "write", path="old.txt", content="过期")["preview"]
        self.desk.fail_bridge(old, "无法辨认下一轮")
        self.desk.on_bridge_can_resume = lambda key: key == old
        callbacks = []
        self.desk.on_bridge_resume = lambda previous, current: callbacks.append((previous, current))
        self.assertEqual(self.api("session")["resumable_mac"], {"id": old})
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.api("bridge/resume", bridge=old), range(2)))
        new = results[0]["id"]
        self.assertEqual(results[0], results[1])
        self.assertEqual(callbacks, [(old, new)])
        self.assertNotEqual(old, new)
        self.assertEqual(self.api("exports/source", bridge=new, id=row)["text"], "第一条总结")
        self.assertEqual(self.api("chat/history")["state"], "ready")
        self.assertIsNone(self.api("overview")["resumable_mac"])
        self.assertIsNone(self.api("overview")["bridge_error"])
        self.assertRaises(RequestError, self.api, "execute", id=pending["id"])
        self.assertRaises(RequestError, self.api, "bridge/answer", bridge=old, id="late", text="迟到的回复")
        self.assertFalse((self.root / "old.txt").exists())
        self.api("chat/send", bridge=new, id="fresh", text="继续")
        self.assertEqual(self.api("bridge/status", bridge=new)["outbound"]["text"], "继续")

    def test_failed_resume_or_new_mac_connection_keeps_original_available(self):
        self.desk.on_bridge_start = lambda *_: None
        with patch.object(sys, "platform", "darwin"):
            old = self.api("bridge/start", kind="mac", question="原问题")["id"]
        self.desk.on_bridge_can_resume = lambda key: key == old
        def unavailable(*_):
            raise ValueError("请打开原聊天")
        self.desk.on_bridge_resume = self.desk.on_bridge_start = unavailable
        self.api("bridge/stop", bridge=old)
        with self.assertRaisesRegex(RequestError, "原聊天"):
            self.api("bridge/resume", bridge=old)
        with patch.object(sys, "platform", "darwin"), self.assertRaisesRegex(RequestError, "原聊天"):
            self.api("bridge/start", kind="mac")
        self.assertEqual(self.api("overview")["resumable_mac"], {"id": old})
        self.assertEqual(self.api("chat/history")["messages"][0]["text"], "原问题")
        self.assertRaises(RequestError, self.api, "bridge/resume", bridge="different")
        self.desk.on_bridge_resume = lambda *_: None
        self.assertNotEqual(self.api("bridge/resume", bridge=old)["id"], old)


if __name__ == "__main__":
    unittest.main()
