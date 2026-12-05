import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from localdesk.engine import Engine
from localdesk.protocol import (BatchFormatError, classify_bridge_message, instructions, parse_bridge_request,
                                parse_request)
from localdesk.server import DeskServer, RequestError


def batch(*items):
    return json.dumps([{"tool": tool, "args": args} for tool, args in items])


class BatchWireTests(unittest.TestCase):
    def test_array_parses_as_batch_request(self):
        text = batch(("search", {"query": "x"}), ("read", {"path": "a.md"}))
        request = parse_bridge_request(text)
        self.assertEqual(request["tool"], "batch")
        self.assertEqual(tuple(item["tool"] for item in request["items"]), ("search", "read"))
        self.assertEqual(classify_bridge_message(text), {"kind": "request"})
        fenced = "```json\n" + text + "\n```"
        self.assertEqual(parse_bridge_request(fenced)["tool"], "batch")

    def test_structural_problems_reject_the_whole_array(self):
        cases = [
            batch(("read", {"path": "a"})),
            batch(("search", {}), ("command", {"command": "ls", "surprise": 1})),
            batch(("search", {}), ("ask_user", {})),
            batch(("search", {}), ("edit", {"path": "a", "edits": [{"old_text": "x", "new_text": "y"}]})),
            batch(("search", {}), (["read"], {})),
            batch(("search", {}), ({"name": "read"}, {})),
            batch(("search", {}), ("read", None)),
            '[{"tool":"search","args":{}},5]',
            '[{"tool":"search","args":{}},{"result":{"tool":"read"}}]',
            json.dumps([{"tool": "search", "args": {}}] + [{"tool": "read", "args": {}}] * 8),
        ]
        for text in cases:
            with self.subTest(text=text[:40]):
                self.assertRaises(BatchFormatError, parse_bridge_request, text)
                verdict = classify_bridge_message(text)
                self.assertEqual((verdict["kind"], verdict["tool"]), ("tool_error", "batch"))
                self.assertIn("批量请求格式错误", verdict["error"])

    def test_manual_transfer_uses_the_same_batch_shape(self):
        text = batch(("read", {"path": "a"}), ("command", {"command": "echo ok"}))
        self.assertEqual(parse_request(text), parse_bridge_request(text))
        self.assertRaises(BatchFormatError, parse_request, batch(("read", {"path": "a"})))

    def test_guides_mention_batching(self):
        guide = instructions({})
        self.assertIn("results 数组", guide)
        self.assertIn("批量数组", guide)


class BatchServerTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        (self.root / "a.md").write_text("alpha content", encoding="utf-8")
        (self.root / "b.md").write_text("beta content", encoding="utf-8")
        (self.root / "big.md").write_text("x" * 20000, encoding="utf-8")
        self.desk = DeskServer(Engine(self.root, {}), self.root, {})
        self.addCleanup(self.desk.server_close)
        self.bridge = self.desk.dispatch("/api/bridge/start", {"kind": "web"})["id"]

    def api(self, route, **body):
        return self.desk.dispatch("/api/" + route, body)

    def results(self, reply):
        return [element["result"] for element in json.loads(reply["reply"])["results"]]

    def tool_rows(self):
        return [row for row in self.api("chat/history")["messages"] if row["role"] == "tool"]

    def test_auto_batch_executes_every_item_with_one_reply(self):
        self.api("policy", mode="read")
        reply = self.api("bridge/request", bridge=self.bridge, id="b1",
                         text=batch(("read", {"path": "a.md"}), ("read", {"path": "missing.md"}),
                                    ("list", {"path": "."})))
        self.assertEqual(reply["state"], "done")
        first, second, third = self.results(reply)
        self.assertEqual((first["tool"], first["text"]), ("read", "alpha content"))
        self.assertIn("error", second)
        self.assertEqual(third["tool"], "list")
        self.assertFalse(self.desk.pending)
        self.assertEqual([(row["tool"], row["state"]) for row in self.tool_rows()],
                         [("read", "executed"), ("read", "error"), ("list", "executed")])
        status = self.api("bridge/status", bridge=self.bridge)
        self.assertEqual((status["last"]["tool"], status["last"]["outcome"]), ("batch", "error"))
        self.api("bridge/ack", bridge=self.bridge, id="b1")
        self.assertIsNone(self.desk.bridge.turn)

    def test_replayed_batch_message_stays_inert(self):
        self.api("policy", mode="read")
        body = batch(("read", {"path": "a.md"}), ("read", {"path": "b.md"}))
        first = self.api("bridge/request", bridge=self.bridge, id="replay", text=body)
        self.assertEqual(self.api("bridge/request", bridge=self.bridge, id="replay", text=body), first)
        self.api("bridge/ack", bridge=self.bridge, id="replay")
        self.assertRaises(RequestError, self.api, "bridge/request", bridge=self.bridge, id="replay", text=body)

    def test_batch_read_rows_identify_bad_parameters_and_keep_working(self):
        item = {"path": "a.md", "max_lines": 1}
        reply = self.api("bridge/request", bridge=self.bridge, id="invalid-read-args",
                         text=batch(("read", item), ("read", {"path": "b.md", "limit": 1})))
        self.assertEqual(reply["state"], "pending")
        failed, pending = self.tool_rows()
        self.assertIn("a.md", failed["title"])
        self.assertIn("max_lines", failed["tool_error"])
        self.assertIn("按行使用 path、start、limit", failed["tool_error"])
        self.assertEqual(json.loads(failed["raw_request"]), {"tool": "read", "args": item})
        self.assertIn("b.md", pending["title"])
        failed_result, success = self.results(self.api("execute", id=reply["preview"]["id"]))
        self.assertEqual(failed_result["code"], "tool_preview_error")
        self.assertIn("按行使用 path、start、limit", failed_result["error"])
        self.assertEqual(success["text"], "beta content")
        events = self.api("diagnostics/export", events=[])["events"]
        self.assertTrue(any(event["code"] == "execution_error" and event.get("tool") == "batch" for event in events))

    def test_ask_mode_presents_items_sequentially(self):
        reply = self.api("bridge/request", bridge=self.bridge, id="seq",
                         text=batch(("read", {"path": "a.md"}), ("read", {"path": "b.md"}), ("list", {})))
        self.assertEqual(reply["state"], "pending")
        self.assertEqual((reply["preview"]["index"], reply["preview"]["total"]), (1, 3))
        seen = []
        for expected in ("alpha content", "beta content", None):
            reply = self.api("execute", id=reply["preview"]["id"])
            seen.append(reply)
            if expected is not None:
                self.assertEqual(reply["state"], "pending")
                self.assertEqual(reply["preview"]["index"], len(seen) + 1)
        self.assertEqual(reply["state"], "done")
        alpha, beta, listing = self.results(reply)
        self.assertEqual((alpha["text"], beta["text"]), ("alpha content", "beta content"))
        self.assertEqual(listing["tool"], "list")
        self.api("bridge/ack", bridge=self.bridge, id="seq")

    def test_denied_item_continues_the_batch(self):
        reply = self.api("bridge/request", bridge=self.bridge, id="deny",
                         text=batch(("read", {"path": "a.md"}), ("read", {"path": "b.md"}),
                                    ("list", {"path": "."})))
        reply = self.api("execute", id=reply["preview"]["id"])
        reply = self.api("cancel", id=reply["preview"]["id"])
        self.assertEqual(reply["state"], "pending")
        self.assertEqual(reply["preview"]["index"], 3)
        reply = self.api("execute", id=reply["preview"]["id"])
        self.assertEqual(reply["state"], "done")
        alpha, beta, listing = self.results(reply)
        self.assertEqual(alpha["text"], "alpha content")
        self.assertTrue(beta.get("cancelled"))
        self.assertEqual(listing["tool"], "list")
        self.api("bridge/ack", bridge=self.bridge, id="deny")

    def test_expired_item_time_boxes_the_remaining_batch(self):
        reply = self.api("bridge/request", bridge=self.bridge, id="late",
                         text=batch(("read", {"path": "a.md"}), ("read", {"path": "b.md"})))
        self.desk.pending[reply["preview"]["id"]].expires = time.monotonic() - 1
        self.api("overview")
        payload = json.loads(self.desk.bridge.turn.reply)["results"]
        self.assertTrue(all(element["result"].get("error") == "本机预览已过期。" for element in payload))
        self.assertFalse(self.desk.pending)
        self.assertEqual(self.api("bridge/status", bridge=self.bridge)["last"]["outcome"], "expired")

    def test_reply_stays_within_the_transport_budget(self):
        self.api("policy", mode="read")
        reply = self.api("bridge/request", bridge=self.bridge, id="big",
                         text=batch(*[("read", {"path": "big.md"})] * 3))
        payload = json.loads(reply["reply"])
        self.assertLessEqual(len(json.dumps(payload, ensure_ascii=False).encode("utf-8")), 32 * 1024)
        first, second, third = [element["result"] for element in payload["results"]]
        self.assertEqual(first["text"], "x" * 20000)
        self.assertTrue(second.get("batch_truncated"))
        self.assertLessEqual(len(second.get("text", "")), 1024)
        self.assertTrue(third.get("batch_truncated"))
        self.api("bridge/ack", bridge=self.bridge, id="big")

    def test_batch_budget_keeps_settled_command_status(self):
        content = "x" * 32_300
        (self.root / "big.md").write_text(content, encoding="utf-8")
        self.api("policy", mode="read")
        reply = self.api("bridge/request", bridge=self.bridge, id="large-command-output",
                         text=batch(("read", {"path": "big.md"}),
                                    ("command", {"command": "echo first"}),
                                    ("command", {"command": "echo second"})))
        outputs = [{"exit_code": code, "timed_out": False, "output": "y" * (32 * 1024)} for code in (0, 2)]
        with patch.object(self.desk.engine, "execute", side_effect=outputs) as execute:
            for index in (2, 3):
                self.assertEqual(reply["preview"]["index"], index)
                reply = self.api("execute", id=reply["preview"]["id"])
            self.assertEqual(execute.call_count, 2)

        self.assertLessEqual(len(reply["reply"].encode("utf-8")), 32 * 1024)
        read, success, failure = self.results(reply)
        self.assertEqual(read["text"], content)
        self.assertEqual((success["exit_code"], failure["exit_code"]), (0, 2))
        for receipt in (success, failure):
            self.assertTrue(receipt["batch_truncated"])
            self.assertTrue(receipt["output_truncated"])
            self.assertNotIn("executed", receipt)
        self.assertEqual(self.api("bridge/status", bridge=self.bridge)["last"]["outcome"], "error")
        self.api("bridge/ack", bridge=self.bridge, id="large-command-output")

    def test_stopping_discards_a_waiting_batch_without_leftovers(self):
        reply = self.api("bridge/request", bridge=self.bridge, id="stop-me",
                         text=batch(("read", {"path": "a.md"}), ("read", {"path": "b.md"})))
        self.assertEqual(reply["state"], "pending")
        self.api("bridge/stop", bridge=self.bridge)
        self.assertTrue(self.desk.bridge.stopped)
        self.assertIsNone(self.desk.bridge.turn)
        self.assertFalse(self.desk.pending)
        rows = [row for row in self.tool_rows() if row["tool"] == "read"]
        self.assertTrue(all(row["state"] == "stopped" for row in rows), rows)

    def test_batch_format_error_feeds_back_like_other_tools(self):
        bad = batch(("search", {}), ("ask_user", {}))
        reply = self.api("bridge/request", bridge=self.bridge, id="bad", text=bad)
        self.assertEqual(reply["state"], "done")
        result = json.loads(reply["reply"])["result"]
        self.assertEqual((result["code"], result["executed"]), ("invalid_tool_request", False))
        self.assertIn("批量请求格式错误", result["error"])
        self.assertEqual(self.api("bridge/classify", bridge=self.bridge, text=bad)["kind"], "tool_error")

    def test_echoed_batch_results_are_recognized_as_answers(self):
        self.api("policy", mode="read")
        self.api("bridge/request", bridge=self.bridge, id="echo",
                 text=batch(("read", {"path": "a.md"}), ("read", {"path": "b.md"})))
        self.api("bridge/ack", bridge=self.bridge, id="echo")
        echoed = json.dumps({"results": [{"result": {"tool": "read", "text": '{"tool":"read","args":{"path":"a.md"}}'}}]},
                            ensure_ascii=False)
        self.assertEqual(self.api("bridge/classify", bridge=self.bridge, text=echoed)["kind"], "answer")

    def test_command_item_gets_its_own_review_card(self):
        reply = self.api("bridge/request", bridge=self.bridge, id="cmd",
                         text=batch(("read", {"path": "a.md"}), ("command", {"command": "echo p2-ok", "cwd": "."})))
        reply = self.api("execute", id=reply["preview"]["id"])
        self.assertEqual(reply["state"], "pending")
        preview = reply["preview"]
        self.assertEqual((preview["tool"], preview["index"]), ("command", 2))
        self.assertEqual(preview["command"], "echo p2-ok")
        self.assertIn("whitelistable", preview)
        reply = self.api("execute", id=preview["id"])
        self.assertEqual(reply["state"], "done")
        alpha, command = self.results(reply)
        self.assertEqual(alpha["text"], "alpha content")
        self.assertEqual(command["tool"], "command")
        self.assertEqual(command["exit_code"], 0)
        self.assertIn("p2-ok", command["output"])
        self.assertIsNone(self.desk.active_command)
        self.api("bridge/ack", bridge=self.bridge, id="cmd")

    def test_allowlisted_literal_command_runs_directly_in_batch(self):
        self.api("policy", mode="all")
        self.api("allowlist/add", entry="git --version")
        reply = self.api("bridge/request", bridge=self.bridge, id="auto",
                         text=batch(("read", {"path": "a.md"}), ("command", {"command": "git --version"})))
        self.assertEqual(reply["state"], "done")
        alpha, command = self.results(reply)
        self.assertEqual(alpha["text"], "alpha content")
        self.assertEqual(command["exit_code"], 0)
        self.assertEqual(command["authorization"], "allowlist")
        self.assertIsNone(self.desk.active_command)
        self.assertFalse(self.desk.pending)
        self.api("bridge/ack", bridge=self.bridge, id="auto")

    def test_remembered_batch_command_joins_the_allowlist(self):
        self.api("policy", mode="all")
        reply = self.api("bridge/request", bridge=self.bridge, id="remember",
                         text=batch(("command", {"command": "git --version"}),
                                    ("read", {"path": "a.md"})))
        self.assertEqual(reply["state"], "pending")
        self.assertEqual(reply["preview"]["tool"], "command")
        self.assertTrue(reply["preview"]["whitelistable"])
        reply = self.api("execute", id=reply["preview"]["id"], remember=True)
        self.assertEqual(reply["state"], "done")
        command, alpha = self.results(reply)
        self.assertEqual(command["exit_code"], 0)
        self.assertTrue(command["allowlist_saved"])
        self.assertEqual(alpha["text"], "alpha content")
        entries = self.api("allowlist/remove", entry="git --version")["allowlist"]
        self.assertEqual(entries, [])
        self.api("bridge/ack", bridge=self.bridge, id="remember")

    def test_denied_command_item_continues_the_batch(self):
        reply = self.api("bridge/request", bridge=self.bridge, id="deny-cmd",
                         text=batch(("command", {"command": "echo nope"}), ("read", {"path": "a.md"})))
        self.assertEqual(reply["preview"]["tool"], "command")
        reply = self.api("cancel", id=reply["preview"]["id"])
        self.assertEqual(reply["state"], "pending")
        self.assertEqual(reply["preview"]["tool"], "read")
        reply = self.api("execute", id=reply["preview"]["id"])
        self.assertEqual(reply["state"], "done")
        command, alpha = self.results(reply)
        self.assertTrue(command.get("cancelled"))
        self.assertEqual(alpha["text"], "alpha content")
        self.api("bridge/ack", bridge=self.bridge, id="deny-cmd")


if __name__ == "__main__":
    unittest.main()
