"""Verify the command wire formats through native approval and manual preview."""

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from localdesk import engine as engine_module
from localdesk.desktop import DesktopBridge
from localdesk.engine import Engine
from localdesk.mac_chat import MacChat, _signature, _turn_key, _turns
from localdesk.server import DeskServer

if __package__:
    from .test_mac_chat import ChatWindow, Node, code_response, code_widget
else:
    from test_mac_chat import ChatWindow, Node, code_response, code_widget


CASES = json.loads(Path(__file__).with_name("command-wire-cases.json").read_text(encoding="utf-8"))
TOOL_CASES = json.loads(Path(__file__).with_name("tool-wire-cases.json").read_text(encoding="utf-8"))


class MacCommandWireTests(unittest.TestCase):
    def test_echo_of_read_result_in_native_backlog_is_content(self):
        text = next(c["text"] for c in CASES if c["name"] == "regex-v1")
        window, native = ChatWindow(), MacChat()
        native.ax, native.window, native.marker = window.api, window.window, "[Local Desk echo]"
        native.settle_seconds = 0
        window.user(native.marker + "\nfixture")
        window.model('{"tool":"read","args":{"path":"example.txt"}}')
        pane = window.editor.get("AXParent").get("AXParent")
        native.last = _signature(_turns(pane))
        with patch("localdesk.mac_chat.time.sleep"):
            self.assertTrue(native.send(json.dumps({"result": {"tool": "read", "text": text}})))
        window.rows.children.append(code_response(text))
        window.user("a later question")
        window.model("later answer")
        self.assertIsNone(native.poll())
        self.assertEqual(native.poll(), text)
        self.assertTrue(native.awaiting_reply)
        self.assertIsNone(native.poll())
        self.assertEqual(native.poll(), "later answer")

    def test_native_waits_for_completed_message_and_handles_fence_redraw(self):
        window, native = ChatWindow(), MacChat()
        native.ax, native.window, native.marker = window.api, window.window, "[Local Desk wire]"
        native.settle_seconds = 0
        window.user(native.marker + "\nfixture")
        window.model("ready")
        pane = window.editor.get("AXParent").get("AXParent")
        native.last = _signature(_turns(pane))
        window.user("test")
        text = next(c["text"] for c in CASES if c["name"] == "regex-v1")
        window.rows.children.append(Node("AXRow", Node("AXGroup", code_widget(text))))
        self.assertIsNone(native.poll())
        self.assertIsNone(native.poll())
        self.assertIsNone(native.candidate)
        # The AX copy control exposes either its original body or the fenced rendering.
        fenced = "```text\n" + text + "\n```"
        self.assertEqual(_turn_key(("assistant", text)), _turn_key(("assistant", fenced)))
        window.rows.children[-1] = code_response(fenced)
        self.assertIsNone(native.poll())
        window.rows.children[-1] = code_response(text)
        self.assertEqual(native.poll(), text)
        native.check_tool_turn()
        self.assertIsNone(native.poll())

    def test_same_replies_through_mac_chat_and_manual_preview(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Mirror the locations in the incident so grep has no missing inputs.
            for name in ("src", "local", "events", "scripts"):
                (root / name).mkdir()
            for name in ("README.md", "template.yaml", "build.gradle"):
                (root / name).touch()
            (root / "src" / "example.txt").write_text("ExcelUtil.fill\nExcelUtilXfill\n", encoding="utf-8")
            (root / "src" / "file.txt").touch()
            window, native = ChatWindow(), MacChat()
            native.settle_seconds = 0
            with DeskServer(Engine(root, {}), root, {}) as desk, patch.object(
                    engine_module, "_run_process", wraps=engine_module._run_process) as process:
                desktop = DesktopBridge(desk, factory=lambda: native, interval=0.005)
                def api(route, **body):
                    return desk.dispatch("/api/" + route, body)
                def until(get):
                    end = time.monotonic() + 5
                    while time.monotonic() < end:
                        error = api("overview")["bridge_error"]
                        if error:
                            self.fail(error)
                        value = get()
                        if value:
                            return value
                        time.sleep(0.005)
                    self.fail("Expected native chat state did not appear")
                try:
                    with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api):
                        key = api("bridge/start", kind="mac", question="compare wire formats")["id"]
                    window.model("ready")
                    until(lambda: api("chat/history")["can_send"])
                    for case in CASES + TOOL_CASES:
                        with self.subTest(name=case["name"]):
                            raw, kind = case["text"], case["kind"]
                            # Use ask for the file-tool compatibility case. Commands must
                            # still produce their own card in the most permissive mode.
                            is_file_tool = kind == "request" and case["request"]["tool"] != "command"
                            api("policy", mode="ask" if is_file_tool else "all")
                            before = process.call_count
                            window.user(case["name"])
                            window.rows.children.append(code_response(raw))
                            error_field = {"error":"command_error", "command_error":"command_error",
                                           "tool_error":"tool_error"}.get(kind)
                            if case["name"] == "unknown-complete-goes-to-engine":
                                error_field = "tool_error"
                            if kind != "request" or error_field:
                                def answer():
                                    row = api("chat/history")["messages"][-1]
                                    if error_field:
                                        return row if row.get("raw_request") == raw and row.get("delivery") == "delivered" else None
                                    return row if row["role"] == "assistant" and row["text"] == raw else None
                                row = until(answer)
                                self.assertIsNone(api("bridge/status", bridge=key).get("preview"))
                                self.assertEqual(process.call_count, before)
                                if error_field:
                                    error = row[error_field]
                                    self.assertIn(case.get("contains", "未知工具"), error)
                                    if error_field == "command_error":
                                        self.assertIn("命令格式错误，尚未执行", error)
                                        self.assertIn("LOCALDESK_COMMAND_V1", error)
                                    with self.assertRaises(ValueError) as manual:
                                        api("preview", text=raw)
                                    self.assertEqual(str(manual.exception), error)
                                    reply = json.loads(native.receipt_rows[-1][1])["result"]
                                    self.assertEqual(reply["error"], error)
                                    self.assertFalse(reply["executed"])
                                    window.model("format feedback received " + case["name"])
                                    until(lambda: api("chat/history")["can_send"])
                                else:
                                    self.assertNotIn("command_error", row)
                                    self.assertNotIn("tool_error", row)
                                continue
                            args = case["request"]["args"]
                            card = until(lambda: api("bridge/status", bridge=key).get("preview"))
                            manual = api("preview", text=raw)
                            self.assertEqual(card["detail"], manual["detail"])
                            self.assertEqual(card["tool"], case["request"]["tool"])
                            if not is_file_tool:
                                self.assertEqual(card["detail"].split("\n\n", 1)[1], args["command"])
                                for ticket in (card, manual):
                                    plan = desk.pending[ticket["id"]].operation.state
                                    self.assertEqual((plan.content, plan.path, plan.timeout_seconds or 30),
                                                     (args["command"], args.get("cwd", "."), args.get("timeout_seconds", 30)))
                            api("cancel", id=manual["id"])
                            self.assertEqual(process.call_count, before)
                            if case["name"] == "regex-v1" and os.name == "posix" and shutil.which("grep"):
                                result = api("execute", id=card["id"])["result"]
                                self.assertEqual(result["exit_code"], 0)
                                self.assertEqual(result["output"].strip(), "src/example.txt:1:ExcelUtil.fill")
                                self.assertEqual(process.call_args.args[0][-1], args["command"])
                                with self.assertRaises(ValueError):
                                    api("execute", id=card["id"])
                                self.assertEqual(process.call_count, before + 1)
                            else:
                                api("cancel", id=card["id"])
                            until(lambda: api("bridge/status", bridge=key)["state"] == "idle")
                            window.model("complete " + case["name"])
                            until(lambda: api("chat/history")["can_send"])
                finally:
                    desktop.close()
