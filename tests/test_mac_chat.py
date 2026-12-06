import json
import plistlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace

from localdesk.mac_chat import MacChat, _check_composer, _quotes_posted_result, _response_actions, _signature, _turn_key, _turns
from localdesk.mac_ax import _localized_labels
from localdesk.protocol import instructions, parse_bridge_request
from localdesk.desktop import DesktopBridge
from localdesk.engine import Engine
from localdesk import engine as engine_module
from localdesk.server import DeskServer


class Node:
    def __init__(self, role, *children, **attrs):
        self.children = list(children)
        self.attrs = {"AXRole": role, **attrs}

    def text(self, key):
        value = self.get(key)
        return value if isinstance(value, str) else ""

    def get(self, key):
        return self.attrs.get(key)

    def same(self, other):
        return self is other

    def set_text(self, text):
        self.attrs["AXValue"] = text


def response(*nodes):
    toolbar = Node("AXGroup", Node("AXButton", AXIdentifier="copy-button"))
    return Node("AXRow", Node("AXCell", Node("AXGroup", *nodes, toolbar)))


def code_widget(body=None):
    attrs = {"AXIdentifier": "code-widget-download-button-code-widget-download-button-code-widget-copy-button-code-widget-copy-button",
             "AXValue": "\ufffc", "AXHelp": "下载代码、下载代码、复制、复制"}
    if body is not None:
        attrs["AXDescription"] = body
    return Node("AXButton", **attrs)


def code_response(body=None, *, inline_actions=False):
    widget = code_widget(body)
    if inline_actions:
        return Node("AXRow", Node("AXCell", Node("AXGroup", widget, Node("AXButton", AXIdentifier="copy-button"))))
    return response(widget)


class ChatWindow:
    """The editor, post action and transcript exposed by the native chat AX tree."""
    def __init__(self):
        self.editor = Node("AXTextArea", AXValue="")
        self.rows = Node("AXGroup")
        post = Node("AXButton", AXIdentifier="send_button", AXEnabled=False)
        field = Node("AXScrollArea", self.editor)
        pane = Node("AXGroup", field, Node("AXButton", AXIdentifier="tab_stop_model_selector"),
                    post, Node("AXScrollArea", self.rows))
        self.editor.attrs["AXParent"] = field
        field.attrs["AXParent"] = pane
        self.window = Node("AXWindow", pane)
        self.api = SimpleNamespace(app=Node("AXApplication", AXMainWindow=self.window), attachment_labels=set(),
                                   footer_labels={"Gemini 是一款 AI 工具，其回答未必正确无误。"}, stop_labels={"停止回答"})

        def fill(text):
            self.editor.attrs["AXValue"] = text
            post.attrs["AXEnabled"] = bool(text)

        def submit():
            self.user(self.editor.get("AXValue"))
            fill("")

        self.editor.set_text = fill
        post.press = submit

    def user(self, text):
        self.rows.children.append(Node("AXRow", Node("AXCell", Node("AXHeading", AXDescription=text))))

    def model(self, text):
        self.rows.children.append(response(Node("AXStaticText", AXValue=text)))


class MacChatTests(unittest.TestCase):
    def setUp(self):
        self.chat = MacChat()
        self.chat.marker = "[Local Desk test]"
        self.turns = [("user", "[Local Desk test]\nInstructions"), ("assistant", '{"tool":"list","args":{}}')]
        self.editor = Node("AXTextArea", AXValue="")
        self.pane = Node("AXGroup")
        self.chat._view = Mock(return_value=(self.editor, self.pane, self.turns))
        self.chat.ax = Mock(attachment_labels=set())

    def test_full_response_including_surrounding_prose(self):
        user = Node("AXRow", Node("AXHeading", AXDescription="Question"))
        explicit = response(Node("AXHeading", AXDescription="A quoted example"),
                            Node("AXButton", AXIdentifier="code-widget-copy", AXDescription='```json\n{}\n```'))
        partial = Node("AXRow", Node("AXStaticText", AXDescription="Unfinished"))
        pane = Node("AXGroup", Node("AXScrollArea", Node("AXGroup", user, explicit, partial)))
        self.assertEqual(_turns(pane), [("user", "Question"), ("assistant", "A quoted example\n```json\n{}\n```")])

    def test_same_code_control_and_distinct_duplicate_or_mixed_content(self):
        request = {"tool": "command", "args": {"command": "echo localdesk-check"}}
        fenced = "```json\n" + json.dumps(request) + "\n```"
        widget = code_widget(fenced)
        other = code_widget(fenced)
        # Different AX wrappers for the same underlying native element compare equal via AX.
        alias = code_widget(fenced)
        alias.same = lambda previous: previous is widget
        for case, content in (
            ("one widget", [widget]),
            ("same element", [widget, Node("AXGroup", alias)]),
            ("two distinct widgets", [widget, other]),
            ("step before code", [Node("AXStaticText", AXValue="第一步：检查项目。"), widget]),
            ("example after code", [widget, Node("AXStaticText", AXValue="以上只是示例。")]),
            ("two objects in one widget", [code_widget(fenced + "\n" + fenced)]),
            ("placeholder with code", [code_widget(), widget]),
        ):
            with self.subTest(case=case):
                pane = Node("AXGroup", Node("AXScrollArea", response(*content)))
                role, text = _turns(pane)[0]
                self.assertEqual(role, "assistant")
                if case in ("one widget", "same element"):
                    self.assertEqual(parse_bridge_request(text), request)
                else:
                    with self.assertRaises(ValueError):
                        parse_bridge_request(text)

    @unittest.skipUnless(shutil.which("git"), "requires git for the synthetic repository")
    def test_consecutive_git_commands_each_require_native_desk_approval(self):
        window, native = ChatWindow(), MacChat()
        native.settle_seconds = 0.005
        first = "git status --short"
        second = ('git status --short && echo "=== DIFF STAT ===" && git diff --stat && git diff --cached --stat '
                  '&& echo "=== MAIN DIFF ===" && git diff src/main')
        valid = json.dumps({"tool": "command", "args": {"command": first, "cwd": "."}})
        native_second = 'LOCALDESK_COMMAND_V1\n{"cwd":"."}\n' + second
        fence = "```text\n" + native_second + "\n```"
        def until(get):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                result = get()
                if result:
                    return result
                time.sleep(0.005)
            self.fail("expected desk state did not appear")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(["git", "init", "--quiet", "--template=", "."], cwd=root, check=True)
            source = root / "src/main/Example.txt"
            source.parent.mkdir(parents=True)
            source.write_bytes(b"base\n")
            subprocess.run(["git", "-c", "core.hooksPath=disabled-hooks", "add", "--", "src/main/Example.txt"],
                           cwd=root, check=True, capture_output=True)
            source.write_bytes(b"base\nsynthetic-line\n")
            engine = Engine(root, {})
            with DeskServer(engine, root, {}) as desk, patch.object(engine, "execute", wraps=engine.execute) as execute:
                desktop = DesktopBridge(desk, factory=lambda: native, interval=0.005)
                def executed():
                    return [c.args[0].content for c in execute.call_args_list if c.args[0].tool == "command"]
                def history():
                    return desk.dispatch("/api/chat/history", {})["messages"]
                try:
                    with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api):
                        key = desk.dispatch("/api/bridge/start", {"kind": "mac", "question": "检查合成项目的 Git 变更"})["id"]
                    desk.dispatch("/api/policy", {"mode": "all"})
                    def pending():
                        return desk.dispatch("/api/bridge/status", {"bridge": key}).get("preview")
                    window.rows.children.append(response(Node("AXStaticText", AXValue="第一步。以下是请求示例："),
                                                         Node("AXButton", AXIdentifier="code-widget-copy", AXDescription=valid)))
                    until(lambda: history()[-1]["role"] == "assistant")
                    self.assertIsNone(pending())
                    self.assertEqual(executed(), [])
                    self.assertIn("请求示例", history()[-1]["text"])
                    window.user("请现在逐条执行")
                    window.rows.children.append(code_response(valid, inline_actions=True))
                    one = until(pending)
                    self.assertEqual(one["tool"], "command")
                    self.assertTrue(one["detail"].endswith(first))
                    self.assertEqual(executed(), [])
                    pane = window.editor.get("AXParent").get("AXParent")
                    post = next(n for n in pane.children if n.text("AXIdentifier") == "send_button")
                    original_post = post.press
                    def submit():
                        original_post()
                        if post.press.call_count == 1:
                            window.rows.children.append(code_response())  # Currently only U+FFFC is exposed.
                        else:
                            window.model("两次变更检查已完成。")
                    post.press = Mock(side_effect=submit)
                    answer = desk.dispatch("/api/execute", {"id": one["id"]})["result"]
                    self.assertEqual(answer["exit_code"], 0)
                    self.assertIn("src/main/Example.txt", answer["output"])
                    until(lambda: history()[-1].get("delivery") == "delivered")
                    self.assertIsNone(pending())
                    self.assertEqual(executed(), [first])
                    widget = code_widget(fence)
                    window.rows.children[-1] = response(widget, Node("AXGroup", widget))
                    two = until(pending)
                    self.assertNotEqual(one["id"], two["id"])
                    self.assertTrue(two["detail"].endswith(second))
                    self.assertEqual(executed(), [first])
                    with self.assertRaises(ValueError):
                        desk.dispatch("/api/execute", {"id": one["id"]})
                    answer = desk.dispatch("/api/execute", {"id": two["id"]})["result"]
                    self.assertEqual(answer["exit_code"], 0)
                    for evidence in ("=== DIFF STAT ===", "=== MAIN DIFF ===", "+synthetic-line"):
                        self.assertIn(evidence, answer["output"])
                    until(lambda: history()[-1]["text"] == "两次变更检查已完成。")
                    self.assertEqual(executed(), [first, second])
                    cards = [m for m in history() if m["role"] == "tool"]
                    self.assertEqual([(m["tool"], m["state"], m["delivery"]) for m in cards],
                                     [("command", "executed", "delivered")] * 2)
                    self.assertEqual(post.press.call_count, 2)
                finally:
                    desktop.close()

    def test_nested_table_rows_are_content_and_cannot_be_dispatched_as_tools(self):
        def cell(text):
            return Node("AXCell", Node("AXStaticText", AXValue=text))
        rows = [Node("AXRow", cell("内容"), cell("名称")),
                Node("AXRow", cell("文件"), cell("示例.md")),
                Node("AXRow", cell("示例"), cell('{"tool":"list","args":{}}'))]
        table = Node("AXTable", *rows, Node("AXColumn", *rows), AXRows=rows)
        prompt = Node("AXRow", Node("AXHeading", AXDescription="请提供表格"))
        partial = Node("AXRow", Node("AXGroup", Node("AXHeading", AXDescription="清单"), Node("AXScrollArea", table)))
        transcript = Node("AXTable", prompt, partial)
        pane = Node("AXGroup", Node("AXScrollArea", transcript))
        self.assertEqual(_turns(pane), [("user", "请提供表格")])
        transcript.children[-1] = response(Node("AXHeading", AXDescription="清单"), Node("AXScrollArea", table),
                                           Node("AXStaticText", AXValue="表后说明"))
        self.assertEqual(_turns(pane), [("user", "请提供表格"),
            ("assistant", '清单\n| 内容 | 名称 |\n| --- | --- |\n| 文件 | 示例.md |\n| 示例 | {"tool":"list","args":{}} |\n表后说明')])

    def test_native_copy_body_preserves_markdown_and_excludes_action_labels_and_disclaimer(self):
        markdown = "## 合成总结\n| 项目 | 状态 |\n|---|---|\n| 蓝杉 | 完成 |\n| 银杏 | 待查 |\n"
        model = Node("AXRow", Node("AXCell", Node("AXGroup",
                     Node("AXButton", AXIdentifier="copy-button-copy-button", AXDescription=markdown),
                     Node("AXGroup", Node("AXButton", AXIdentifier="thumb-up-unselected"),
                          Node("AXButton", AXDescription="Regenerate"),
                          Node("AXButton", AXIdentifier="copy-button", AXDescription="Copy response"),
                          Node("AXButton", AXDescription="More actions")))))
        user = Node("AXRow", Node("AXCell", Node("AXGroup", Node("AXHeading", AXDescription="请总结"))))
        disclaimer = Node("AXRow", Node("AXCell", Node("AXGroup", Node("AXGroup", AXDescription="免责声明"))))
        transcript = Node("AXTable", AXRows=[user, model, disclaimer, Node("AXRow", Node("AXCell"))])
        self.assertEqual(_turns(Node("AXGroup", Node("AXScrollArea", transcript))),
                         [("user", "请总结"), ("assistant", markdown)])

    def test_native_table_preserves_paths_pipes_and_a_wider_data_row(self):
        def row(*cells):
            return Node("AXRow", *(Node("AXCell", AXDescription=value) for value in cells))
        table = Node("AXTable", row("路径"), row(r"C:\Docs\test.md", r"A\|B"))
        pane = Node("AXGroup", Node("AXScrollArea", response(table)))
        self.assertEqual(_turns(pane), [("assistant", "| 路径 |  |\n| --- | --- |\n" + r"| C:\Docs\test.md | A\\\|B |")])

    def test_rich_response_description_retains_table_hidden_by_flat_text_area(self):
        markdown = ("### 交付文件\n\n| 文件 | 定位与内容 |\n| --- | --- |\n"
                    "| `docs/design.md` | 设计规范与验收清单。 |\n"
                    "| `docs/preview.html` | 可直接打开的交互原型。 |\n\n表后说明。")
        flattened = "文件\n定位与内容\ndocs/design.md\n设计规范与验收清单。\ndocs/preview.html\n可直接打开的交互原型。"
        body = Node("AXGroup", Node("AXHeading", AXDescription="交付文件"),
                    Node("AXGroup", Node("AXTextArea", AXValue=flattened),
                         Node("AXButton", AXIdentifier="copy-button", AXDescription="复制表格")),
                    Node("AXStaticText", AXValue="表后说明。"), AXDescription=markdown)
        pane = Node("AXGroup", Node("AXScrollArea", response(body)))
        self.assertEqual(_turns(pane), [("assistant", markdown)])

    def test_original_table_source_does_not_duplicate_nested_container_text(self):
        markdown = "| 文件 | 说明 |\n| --- | --- |\n| `notes.md` | 使用说明 |"
        flat = "文件\n说明\nnotes.md\n使用说明"
        inner = Node("AXGroup", Node("AXTextArea", AXValue=flat), AXDescription=markdown)
        body = Node("AXGroup", inner, AXDescription=markdown)
        pane = Node("AXGroup", Node("AXScrollArea", response(body)))
        self.assertEqual(_turns(pane), [("assistant", markdown)])
        self.assertEqual(_turns(pane)[0][1].count("notes.md"), 1)

    def test_rich_table_source_still_requires_real_response_completion(self):
        markdown = "| 请求 |\n| --- |\n| 普通资料 |"
        body = Node("AXGroup", Node("AXTextArea", AXValue="请求\n普通资料"), AXDescription=markdown)
        user = Node("AXRow", Node("AXHeading", AXDescription="列出资料"))
        unfinished = Node("AXRow", Node("AXCell", body))
        transcript = Node("AXGroup", user, unfinished)
        pane = Node("AXGroup", Node("AXScrollArea", transcript))
        self.assertEqual(_turns(pane), [("user", "列出资料")])
        body.children.append(Node("AXGroup", Node("AXButton", AXIdentifier="copy-button", AXDescription="Copy response"),
                                  Node("AXButton", AXIdentifier="thumb-up-unselected"),
                                  Node("AXButton", AXIdentifier="thumb-down-unselected")))
        self.assertEqual(_turns(pane), [("user", "列出资料"), ("assistant", markdown)])

    def test_table_copy_button_does_not_complete_a_streaming_response(self):
        for label in ("复制表格", "Copy table"):
            with self.subTest(label=label):
                markdown = "| 文件 | 状态 |\n| --- | --- |\n| notes.md | 待确认 |"
                table = Node("AXGroup", Node("AXTextArea", AXValue="文件\n状态\nnotes.md\n待确认"),
                             Node("AXButton", AXIdentifier="copy-button", AXDescription=label))
                body = Node("AXGroup", table, AXDescription=markdown)
                user = Node("AXRow", Node("AXHeading", AXDescription="列出资料"))
                unfinished = Node("AXRow", Node("AXCell", body))
                pane = Node("AXGroup", Node("AXScrollArea", Node("AXGroup", user, unfinished)))
                self.assertEqual(_turns(pane), [("user", "列出资料")])

    def test_real_response_actions_complete_table_without_copy_button_label_leak(self):
        markdown = "| 请求 |\n| --- |\n| 普通资料 |"
        table = Node("AXGroup", Node("AXTextArea", AXValue="请求\n普通资料"),
                     Node("AXButton", AXIdentifier="copy-button", AXDescription="复制表格"))
        body = Node("AXGroup", table, AXDescription=markdown)
        actions = Node("AXGroup", Node("AXButton", AXIdentifier="copy-button", AXDescription="Copy response"),
                       Node("AXButton", AXIdentifier="thumb-up-unselected"),
                       Node("AXButton", AXIdentifier="thumb-down-unselected"))
        row = Node("AXRow", Node("AXCell", Node("AXGroup", body, actions)))
        pane = Node("AXGroup", Node("AXScrollArea", row))
        self.assertEqual(_turns(pane), [("assistant", markdown)])

    def test_table_source_preserves_json_as_data_even_without_other_prose(self):
        request = '{"tool":"command","args":{"command":"echo table-data"}}'
        markdown = "| 请求 |\n| --- |\n| " + request + " |"
        body = Node("AXGroup", Node("AXTextArea", AXValue="请求\n" + request), AXDescription=markdown)
        pane = Node("AXGroup", Node("AXScrollArea", response(body)))
        text = _turns(pane)[0][1]
        self.assertEqual(text, markdown)
        with self.assertRaises(ValueError):
            parse_bridge_request(text)

    def test_group_label_without_valid_markdown_table_keeps_readable_child_text(self):
        flat = "文件\n说明\nnotes.md\n使用说明"
        body = Node("AXGroup", Node("AXTextArea", AXValue=flat), AXDescription="表格")
        pane = Node("AXGroup", Node("AXScrollArea", response(body)))
        self.assertEqual(_turns(pane), [("assistant", flat)])

    def test_user_question_with_a_markdown_table_remains_a_user_turn(self):
        question = "解释这张表：\n| 字段 | 含义 |\n| --- | --- |\n| retry | 重试 |"
        user = Node("AXRow", Node("AXCell", Node("AXGroup",
                    Node("AXHeading", AXDescription=question), AXDescription=question)))
        pane = Node("AXGroup", Node("AXScrollArea", user, response(Node("AXStaticText", AXValue="这是一张参数表。"))))
        self.assertEqual(_turns(pane), [("user", question), ("assistant", "这是一张参数表。")])

    def test_split_table_answer_waits_for_its_action_row_and_never_consumes_another_user(self):
        user = Node("AXRow", Node("AXHeading", AXDescription=self.turns[0][1]))
        title = Node("AXRow", Node("AXCell", Node("AXGroup", Node("AXHeading", AXDescription="合成总结"),
                     Node("AXButton", AXIdentifier="copy-button-copy-button", AXDescription="采集结果"))))
        header = Node("AXRow", Node("AXCell", AXDescription="项目"))
        data = Node("AXRow", Node("AXCell", AXDescription="蓝杉"))
        body = Node("AXRow", Node("AXCell", Node("AXTable", header, data)))
        tail = Node("AXRow", Node("AXCell", Node("AXStaticText", AXValue="已完成。")))
        actions = response()
        transcript = Node("AXTable", user, title, body, tail)
        pane = Node("AXGroup", Node("AXScrollArea", transcript))
        self.chat._view.side_effect = lambda: (self.editor, pane, _turns(pane))
        self.assertIsNone(self.chat.poll())
        self.assertIsNone(self.chat.candidate)
        transcript.children.append(actions)
        with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 2]):
            self.assertIsNone(self.chat.poll())
            self.assertEqual(self.chat.poll(), "合成总结\n采集结果\n| 项目 |\n| --- |\n| 蓝杉 |\n已完成。")
            self.assertIsNone(self.chat.poll())
        # Another pure native heading can be a genuine question, even in the
        # middle of incomplete fragments. Its answer must not be used for ours.
        self.chat.last = None
        other = Node("AXRow", Node("AXCell", Node("AXGroup", Node("AXHeading", AXDescription="第二个问题"))))
        transcript.children = [user, title, other, body, actions]
        self.assertEqual(_turns(pane)[1], ("user", "第二个问题"))
        with self.assertRaisesRegex(ValueError, "上一问"):
            self.chat.poll()
        other.children[0].children[0].children.append(Node("AXImage", AXDescription="随问题附上的图片"))
        self.assertEqual(_turns(pane)[1], ("user", "第二个问题"))
        with self.assertRaisesRegex(ValueError, "上一问"):
            self.chat.poll()

    def test_settled_completed_response_delivered_once_per_turn(self):
        with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 1.3, 1.9]):
            self.assertIsNone(self.chat.poll())
            self.assertIsNone(self.chat.poll())
            self.assertEqual(self.chat.poll(), self.turns[-1][1])
            self.assertIsNone(self.chat.poll())
        self.assertNotEqual(_signature(self.turns), _signature(self.turns * 2))

    def test_read_only_resume_skips_offline_tools_preserves_drafts_and_receives_next_pair(self):
        window, chat = ChatWindow(), MacChat()
        marker = "[Local Desk " + "2a" * 10 + "]"
        tool = '{"tool":"write","args":{"path":"old.txt","content":"offline"}}'
        window.user(marker + "\n工作台说明")
        window.model("连接成功。")
        window.user("断开期间的问题")
        window.model(tool)
        window.rows.children.extend([
            Node("AXRow", Node("AXCell", Node("AXGroup", Node("AXGroup", AXDescription="Gemini 是一款 AI 工具，其回答未必正确无误。")))),
            Node("AXRow", Node("AXCell"))])
        window.editor.set_text("我尚未发出的草稿")
        window.editor.set_text = Mock(side_effect=AssertionError("resume must not edit the draft"))
        pane = window.editor.get("AXParent").get("AXParent")
        next(b for b in pane.children if b.text("AXIdentifier") == "send_button").press = Mock(
            side_effect=AssertionError("resume must not send"))
        with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                patch("localdesk.mac_chat.time.sleep"):
            chat.resume(marker)
        self.assertEqual(chat.marker, marker)
        self.assertEqual(chat.last, _signature(_turns(pane)))
        self.assertIsNone(chat.poll())
        self.assertFalse(chat.send("工作台追问", wait_for_draft=True))
        self.assertEqual(window.editor.get("AXValue"), "我尚未发出的草稿")
        window.user("重连后的新问题")
        window.model("这是新回答。")
        with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 2]):
            self.assertIsNone(chat.poll())
            self.assertEqual(chat.poll(), "这是新回答。")
            self.assertIsNone(chat.poll())

    def test_resume_requires_matching_first_message_and_confirmed_idle_history(self):
        marker = "[Local Desk " + "ab" * 10 + "]"
        for case in ("wrong chat", "detached prefix", "hidden first message", "only user", "unfinished",
                     "loading placeholder", "stop response", "spinner", "sheet", "minimized"):
            with self.subTest(case=case):
                window, chat = ChatWindow(), MacChat()
                first = marker + "\n说明"
                if case == "wrong chat":
                    first = "[Local Desk " + "cd" * 10 + "]\n其他聊天"
                elif case == "detached prefix":
                    first = "其他文字 " + first
                elif case == "hidden first message":
                    window.rows.children.append(Node("AXRow", Node("AXStaticText", AXValue="较早的内容")))
                window.user(first)
                if case != "only user":
                    window.model("以前完成的回答")
                if case == "unfinished":
                    window.rows.children.append(Node("AXRow", Node("AXStaticText", AXValue="尚未完成")))
                elif case == "loading placeholder":
                    window.rows.children.append(Node("AXRow", Node("AXCell", Node("AXGroup"))))
                elif case == "stop response":
                    pane = window.editor.get("AXParent").get("AXParent")
                    pane.children.append(Node("AXButton", AXDescription="停止回答", AXEnabled=True))
                elif case == "spinner":
                    pane = window.editor.get("AXParent").get("AXParent")
                    pane.children.append(Node("AXProgressIndicator"))
                elif case == "sheet":
                    window.window.attrs["AXSheets"] = [Node("AXSheet")]
                elif case == "minimized":
                    window.window.attrs["AXMinimized"] = True
                window.editor.set_text("保留原样")
                with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                        patch("localdesk.mac_chat.time.sleep"), self.assertRaises(ValueError):
                    chat.resume(marker)
                self.assertEqual(window.editor.get("AXValue"), "保留原样")
                self.assertIsNone(chat.ax)
                self.assertIsNone(chat.marker)
                self.assertIsNone(chat.last)
        with patch("localdesk.mac_chat.MacAX") as ax, self.assertRaisesRegex(ValueError, "标记"):
            MacChat().resume("")
        ax.assert_not_called()

    def test_resume_after_missed_native_turn_only_delivers_new_questions(self):
        window, chat = ChatWindow(), MacChat()
        marker = "[Local Desk " + "ac" * 10 + "]"
        tool = '{"tool":"write","args":{"path":"offline.txt","content":"旧请求"}}'
        window.user(marker + "\n工作台说明")
        window.model("已连接")
        window.user("未获得可确认回答的问题")
        window.rows.children.append(Node("AXRow", Node("AXStaticText", AXValue="旧的不完整片段")))
        window.user("原窗口已进入其他问题")
        window.model(tool)
        window.model("归属未知的旧片段")
        window.user("请回复收到")
        window.model("收到")

        # Before reconnecting, ordinary polling must still reject the missed turn.
        chat.ax, chat.window, chat.marker = window.api, window.window, marker
        pane = window.editor.get("AXParent").get("AXParent")
        chat.last = _signature(_turns(pane), 2)
        with self.assertRaisesRegex(ValueError, "上一问"):
            chat.poll()
        with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                patch("localdesk.mac_chat.time.sleep"):
            chat.resume(marker)
        self.assertIsNone(chat.posted_user)
        self.assertIsNone(chat.poll())
        self.assertFalse(chat.awaiting_reply)

        window.user("列出新目录")
        latest = '{"tool":"list","args":{"path":"src"}}'
        window.model(latest)
        with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 2]):
            self.assertIsNone(chat.poll())
            self.assertEqual(chat.poll(), latest)
            self.assertIsNone(chat.poll())

    def test_resume_rejects_mid_snapshot_edits_and_can_retry_without_replaying(self):
        window, chat = ChatWindow(), MacChat()
        marker = "[Local Desk " + "af" * 10 + "]"
        window.user(marker + "\n说明")
        window.model("old")
        window.user("第二问")
        window.model('{"tool":"list","args":{}}')

        def modify_earlier_answer(_):
            window.rows.children[1] = response(Node("AXStaticText", AXDescription="new"))

        with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api):
            with patch("localdesk.mac_chat.time.sleep", side_effect=modify_earlier_answer), \
                    self.assertRaisesRegex(ValueError, "稳定"):
                chat.resume(marker)
            self.assertIsNone(chat.last)
            with patch("localdesk.mac_chat.time.sleep"):
                chat.resume(marker)
        self.assertIsNone(chat.poll())
        window.rows.children[1] = response(Node("AXStaticText", AXDescription="changed again"))
        self.assertIsNone(chat.poll())
        window.rows.children[-1] = response(Node("AXStaticText", AXDescription="尾部回答已被替换"))
        with self.assertRaisesRegex(ValueError, "轮次发生变化"):
            chat.poll()

    def test_resume_uses_installed_locale_for_disclaimer_and_generation_controls(self):
        footer = "Gemini の回答には誤りが含まれることがあります。"
        teen_footer = "回答を確認してください。"
        stop = "回答を停止"
        keys = {"GENERAL_DISCLAIMER_MESSAGE_VIEW_MESSAGE_O18_DEFAULT": footer,
                "GENERAL_DISCLAIMER_MESSAGE_VIEW_MESSAGE_U18_DEFAULT": teen_footer,
                "CHAT_INPUT_STOP_RESPONSE": stop, "ATTACHMENT_CHIP_REMOVE": "添付を削除",
                "UNRELATED": "無関係"}
        with tempfile.TemporaryDirectory() as directory:
            for language, strings in (("ja", keys), ("fr", {"CHAT_INPUT_STOP_RESPONSE": "Arrêter"})):
                path = Path(directory) / "Contents/Resources" / (language + ".lproj") / "App.strings"
                path.parent.mkdir(parents=True)
                path.write_bytes(plistlib.dumps(strings, fmt=plistlib.FMT_BINARY))
            labels = _localized_labels(directory, ("ja-JP",))
        window, chat = ChatWindow(), MacChat()
        window.api.attachment_labels, window.api.footer_labels, window.api.stop_labels = labels
        self.assertIn("添付を削除", labels[0])
        self.assertIn("Gemini is AI and can make mistakes.", labels[1])
        self.assertIn(teen_footer, labels[1])
        self.assertNotIn("無関係", labels[1])
        self.assertNotIn("arrêter", labels[2])
        marker = "[Local Desk " + "bd" * 10 + "]"
        window.user(marker + "\n接続")
        window.model("確認済み")
        leaf = Node("AXGroup", AXDescription=footer)
        window.rows.children.append(Node("AXRow", Node("AXCell", Node("AXGroup", leaf))))
        pane = window.editor.get("AXParent").get("AXParent")
        with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                patch("localdesk.mac_chat.time.sleep"):
            chat.resume(marker)
            self.assertIsNone(chat.poll())
            pane.children.append(Node("AXButton", AXTitle=stop, AXEnabled=True))
            with self.assertRaisesRegex(ValueError, "仍在生成"):
                chat.resume(marker)
            pane.children.pop()
            leaf.attrs["AXDescription"] = footer + "別の応答"
            with self.assertRaisesRegex(ValueError, "未确认"):
                chat.resume(marker)

    def test_completed_empty_nontext_needs_a_stable_action_bar(self):
        window, chat = ChatWindow(), MacChat()
        chat.ax, chat.window, chat.marker = window.api, window.window, "[Local Desk test]"
        window.user(chat.marker + "\n说明")
        window.rows.children.append(response())
        with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 1.2, 1.5, 2.4, 3, 4]):
            self.assertIsNone(chat.poll())
            self.assertIsNone(chat.poll())
            window.rows.children[-1] = response(Node("AXStaticText", AXDescription="稍后出现的正文"))
            self.assertIsNone(chat.poll())
            self.assertEqual(chat.poll(), "稍后出现的正文")
            window.user("另一个问题")
            window.rows.children.append(response())
            self.assertIsNone(chat.poll())
            self.assertEqual(chat.poll(), "[非文本内容]")
            self.assertIsNone(chat.poll())

    def test_resume_tolerates_only_older_completed_widgets_and_layout_changes(self):
        window, chat = ChatWindow(), MacChat()
        marker = "[Local Desk " + "6c" * 10 + "]"
        call = '{"tool":"list","args":{"path":"."}}'
        read = '{"tool":"read","args":{"path":"example.java"}}'
        window.user(marker + "\n说明")
        window.model("普通回答")
        window.user("列目录")
        window.rows.children.append(code_response("```json\n" + call + "\n```"))
        window.user("读文件")
        window.rows.children.append(code_response(inline_actions=True))
        window.user("再列目录")
        window.rows.children.append(code_response(call))
        window.user("最后的问答")
        window.model("已完成")
        def redraw(_):
            window.rows.children[1] = response(Node("AXStaticText", AXValue=" 普通回答\n"))
            window.rows.children[3] = code_response(inline_actions=True)
            window.rows.children[5] = code_response("```json\n" + read + "\n```", inline_actions=True)
            window.rows.children[7] = code_response(json.dumps(json.loads(call), indent=2, sort_keys=True))
        with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                patch("localdesk.mac_chat.time.sleep", side_effect=redraw):
            chat.resume(marker)
        self.assertIsNone(chat.poll())
        pane = window.editor.get("AXParent").get("AXParent")
        self.assertEqual(_turns(pane)[3], ("assistant", "\ufffc"))
        self.assertEqual(_turns(pane)[5], ("assistant", "```json\n" + read + "\n```"))

    def test_resume_requires_a_real_latest_answer_and_stable_roles_and_contents(self):
        marker = "[Local Desk " + "0c" * 10 + "]"
        for changed in ("latest placeholder", "latest replaces text", "old role", "user placeholder",
                        "old edit", "placeholder inside prose", "last question", "last answer", "fewer rows"):
            with self.subTest(changed=changed):
                window, chat = ChatWindow(), MacChat()
                window.user(marker + "\n说明")
                window.model("早先的回答")
                window.user("早先问题")
                window.rows.children.append(code_response() if changed == "old role" else code_response("旧代码"))
                window.user("最近的问题")
                window.rows.children.append(code_response() if changed == "latest placeholder" else code_response("最新回答"))
                def redraw(_):
                    if changed == "latest replaces text":
                        window.rows.children[-1] = code_response()
                    elif changed == "old role":
                        window.rows.children[3] = Node("AXRow", Node("AXHeading", AXDescription="旧代码"))
                    elif changed == "user placeholder":
                        window.rows.children[2] = Node("AXRow", Node("AXHeading", AXDescription="\ufffc"))
                    elif changed in ("old edit", "placeholder inside prose"):
                        window.rows.children[3] = code_response("新代码" if changed == "old edit" else "不同\ufffc")
                    elif changed == "last question":
                        window.rows.children[-2] = Node("AXRow", Node("AXHeading", AXDescription="最近的问题\n"))
                    elif changed == "last answer":
                        window.rows.children[-1] = code_response("另一回答")
                    elif changed == "fewer rows":
                        del window.rows.children[1:3]
                with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                        patch("localdesk.mac_chat.time.sleep", side_effect=redraw), self.assertRaises(ValueError):
                    chat.resume(marker)
                self.assertIsNone(chat.last)

    def test_current_unreadable_widget_never_becomes_a_received_answer_or_an_approved_send(self):
        call = '{"tool":"list","args":{"path":"."}}'
        for restored in (call, '{"tool":"read","args":{"path":"other"}}', None):
            with self.subTest(restored=restored):
                window, chat = ChatWindow(), MacChat()
                chat.ax, chat.window, chat.marker = window.api, window.window, "[Local Desk test]"
                window.user(chat.marker + "\n说明")
                window.rows.children.append(code_response(inline_actions=True))
                for _ in range(3):
                    self.assertIsNone(chat.poll())
                self.assertIsNone(chat.candidate)
                window.rows.children[-1] = code_response(call)
                with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 2]):
                    self.assertIsNone(chat.poll())
                    self.assertEqual(chat.poll(), call)
                window.rows.children[-1] = code_response()
                pane = window.editor.get("AXParent").get("AXParent")
                button = next(n for n in pane.children if n.text("AXIdentifier") == "send_button")
                button.press = Mock(wraps=button.press)
                def restore(_):
                    window.rows.children[1] = code_response(restored)
                with patch("localdesk.mac_chat.time.sleep", side_effect=restore), \
                        patch("localdesk.mac_chat.time.monotonic", side_effect=range(100)):
                    if restored == call:
                        chat.check_tool_turn()
                        window.rows.children[1] = code_response()
                        self.assertTrue(chat.send('{"result":{"entries":[]}}'))
                        button.press.assert_called_once_with()
                    else:
                        with self.assertRaises(ValueError):
                            chat.send('{"result":{"entries":[]}}')
                        button.press.assert_not_called()
                        self.assertEqual(window.editor.text("AXValue"), "")

    def test_idle_desk_remains_sendable_when_a_consumed_answer_temporarily_becomes_an_object(self):
        native, window = MacChat(), ChatWindow()
        native.settle_seconds = 0.005
        masked = code_response()
        sampled = threading.Event()
        seen = 0
        poll = native.poll
        def observe():
            nonlocal seen
            answer = poll()
            if window.rows.children[-1] is masked:
                seen += 1
                if seen >= 2:
                    sampled.set()
            return answer
        def until(check):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if check():
                    return
                time.sleep(0.005)
            self.fail("desk follow-up did not reach the native chat")
        with tempfile.TemporaryDirectory() as tmp, patch.object(native, "poll", side_effect=observe):
            root = Path(tmp)
            with DeskServer(Engine(root, {}), root, {}) as desk:
                desktop = DesktopBridge(desk, factory=lambda: native, interval=0.005)
                try:
                    with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api):
                        key = desk.dispatch("/api/bridge/start", {"kind": "mac", "question": "已完成的问题"})["id"]
                    window.rows.children.append(code_response("这就是完整回复。"))
                    ready = lambda: desk.dispatch("/api/chat/history", {})["can_send"]
                    until(ready)
                    complete = window.rows.children[-1]
                    window.rows.children[-1] = masked
                    self.assertTrue(sampled.wait(2))
                    self.assertTrue(ready())
                    window.rows.children[-1] = complete
                    desk.dispatch("/api/chat/send", {"bridge": key, "id": "after-redraw", "text": "新问题"})
                    pane = window.editor.get("AXParent").get("AXParent")
                    until(lambda: _turns(pane)[-1][0] == "user" and _turns(pane)[-1][1].endswith("新问题"))
                    window.model("新回复")
                    until(ready)
                finally:
                    desktop.close()

    def test_placeholder_cannot_verify_pairing_or_take_the_place_of_a_prior_tool(self):
        window, chat = ChatWindow(), MacChat()
        prompt, reply = "请回复 GLD-123", "GLD-123"
        window.user(prompt)
        window.rows.children.append(code_response())
        with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                patch("localdesk.mac_chat.time.sleep"):
            with self.assertRaises(ValueError):
                chat.pair(prompt, reply)
            window.rows.children[1] = code_response(reply)
            chat.pair(prompt, reply)

        ask = '{"tool":"list","args":{}}'
        read = '{"tool":"read","args":{"path":"note.txt"}}'
        window.user("列出目录再读文件")
        window.rows.children.append(code_response(ask))
        with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 2]):
            self.assertIsNone(chat.poll())
            self.assertEqual(chat.poll(), ask)
        with patch("localdesk.mac_chat.time.sleep"):
            self.assertTrue(chat.send('{"result":{"entries":[]}}'))
        window.rows.children.append(code_response(read))
        window.rows.children[3] = code_response()  # Missing prior tool, even though its next tool is visible.
        self.assertIsNone(chat.poll())
        self.assertIsNone(chat.candidate)
        window.rows.children[3] = code_response(ask)
        with patch("localdesk.mac_chat.time.monotonic", side_effect=[3, 4]):
            self.assertIsNone(chat.poll())
            self.assertEqual(chat.poll(), read)
        window.rows.children[3] = code_response()
        self.assertIsNone(chat.poll())
        self.assertFalse(chat.awaiting_reply)
        # An unrelated old placeholder cannot hide a real replacement of the accepted tool.
        window.rows.children[-1] = code_response(read.replace("note.txt", "other.txt"))
        with self.assertRaisesRegex(ValueError, "无法唯一核对"):
            chat.check_tool_turn()

    def _received_followup_tool(self):
        """The first tool's result was posted and the following request was received once."""
        window, chat = ChatWindow(), MacChat()
        chat.ax, chat.window, chat.marker = window.api, window.window, "[Local Desk receipt]"
        window.user(chat.marker + "\n连接")
        window.model("已连接")
        window.user("先找记录，再读记录")
        window.model('{"tool":"list","args":{"path":"notes"}}')
        pane = window.editor.get("AXParent").get("AXParent")
        chat.last = _signature(_turns(pane))
        button = next(n for n in pane.children if n.text("AXIdentifier") == "send_button")
        button.press = Mock(wraps=button.press)
        receipt = json.dumps({"result": {"path": "notes", "entries": [{"name": "sample.txt", "type": "file"}]}})
        with patch("localdesk.mac_chat.time.sleep"):
            self.assertTrue(chat.send(receipt))
        read = '{"tool":"read","args":{"path":"notes/sample.txt"}}'
        window.model(read)
        chat.settle_seconds = 0
        self.assertIsNone(chat.poll())
        self.assertEqual(chat.poll(), read)
        button.press.assert_called_once_with()
        return window, chat, button

    def test_repeated_question_and_request_need_one_complete_post_receipt(self):
        posted = '{"result":{"entries":[]}}'
        request = '{"tool":"list","args":{}}'
        next_request = '{"tool":"list","args":{"path":"notes"}}'
        for earlier in ('{"result":{"entries":[{"name":"a"}]}}', posted):
            with self.subTest(repeated_receipt=earlier == posted):
                window, chat = ChatWindow(), MacChat()
                chat.ax, chat.window, chat.marker = window.api, window.window, "[Local Desk repeat]"
                window.user(chat.marker + "\n连接")
                window.model("已连接")
                window.user("列出目录")
                window.model(request)
                window.user(earlier)
                window.model("第一次完成")
                window.user("列出目录")
                window.model(request)
                pane = window.editor.get("AXParent").get("AXParent")
                chat.last = _signature(_turns(pane))
                button = next(n for n in pane.children if n.text("AXIdentifier") == "send_button")
                button.press = Mock(wraps=button.press)
                with patch("localdesk.mac_chat.time.sleep"):
                    if earlier == posted:
                        with self.assertRaisesRegex(ValueError, "无法唯一核对"):
                            chat.send(posted)
                        self.assertIsNone(chat.posted_user)
                        self.assertIsNone(chat.receipt_rows)
                    else:
                        self.assertTrue(chat.send(posted))
                        del window.rows.children[2:6]  # Earlier exchange collapses after posting.
                        window.model(next_request)
                        chat.settle_seconds = 0
                        self.assertIsNone(chat.poll())
                        self.assertEqual(chat.poll(), next_request)
                        chat.check_tool_turn()
                        self.assertIsNone(chat.poll())
                button.press.assert_called_once_with()

    def test_preapproval_refuses_duplicate_receipt_or_switch_immediately(self):
        for variant in ("two full matches", "another chat", "another window"):
            with self.subTest(variant=variant):
                window, chat, button = self._received_followup_tool()
                rows = window.rows.children
                if variant == "two full matches":
                    rows.extend(rows[2:])
                elif variant == "another chat":
                    rows[0].children[0].children[0].attrs["AXDescription"] = "[Another Desk]\n连接"
                else:
                    window.api.app.attrs["AXMainWindow"] = Node("AXWindow")
                window.editor.set_text("我在写的草稿")
                with patch("localdesk.mac_chat.time.sleep") as wait, self.assertRaises(ValueError):
                    chat.check_tool_turn()
                wait.assert_not_called()
                self.assertEqual(window.editor.text("AXValue"), "我在写的草稿")
                button.press.assert_called_once_with()

    def test_preapproval_requires_complete_receipt_before_and_after_a_redraw(self):
        window, chat, button = self._received_followup_tool()
        rows = window.rows.children
        complete = rows.copy()
        wire = complete[-2].children[0].children[0].text("AXDescription")
        partial = Node("AXRow", Node("AXHeading", AXDescription=wire[:-8]))
        frames = iter([complete[:-2] + [partial, complete[-1]], complete])
        del rows[-2]  # The new tool remains visible throughout.
        def redraw(_):
            rows[:] = next(frames)
        with patch("localdesk.mac_chat.time.sleep", side_effect=redraw) as wait:
            chat.check_tool_turn()
        self.assertEqual(wait.call_count, 2)
        self.assertIsNone(chat.poll(), "A reappearing receipt must not emit its old request again")
        button.press.assert_called_once_with()

    def test_preapproval_never_accepts_incomplete_or_replaced_receipt(self):
        for variant in ("missing row", "truncated result", "assistant placeholder", "changed result", "changed request"):
            with self.subTest(variant=variant):
                window, chat, button = self._received_followup_tool()
                rows = window.rows.children
                delivered = rows[-2].children[0].children[0]
                if variant == "missing row":
                    del rows[-2]
                elif variant == "truncated result":
                    delivered.attrs["AXDescription"] = delivered.text("AXDescription")[:-8]
                elif variant == "assistant placeholder":
                    rows[-1] = code_response()
                elif variant == "changed result":
                    delivered.attrs["AXDescription"] = '{"result":{"path":"other","entries":[]}}'
                else:
                    rows[-1] = code_response('{"tool":"read","args":{"path":"different.txt"}}')
                incomplete = variant in ("missing row", "truncated result", "assistant placeholder")
                failure = self.assertRaisesRegex(ValueError, "无法唯一核对") if incomplete else self.assertRaises(ValueError)
                clock = (n / 10 for n in range(60))
                with patch("localdesk.mac_chat.time.monotonic", side_effect=clock), \
                        patch("localdesk.mac_chat.time.sleep") as wait, failure:
                    chat.check_tool_turn()
                if incomplete:
                    self.assertTrue(wait.called, "A temporary redraw should get time to recover")
                button.press.assert_called_once_with()

    def test_poll_missing_receipt_times_out_across_observations(self):
        window, chat, button = self._received_followup_tool()
        rows = window.rows.children
        wire = rows.pop(-2).children[0].children[0].text("AXDescription")
        with patch("localdesk.mac_chat.time.monotonic", return_value=10.0) as clock:
            self.assertIsNone(chat.poll())
            rows.insert(-1, Node("AXRow", Node("AXHeading", AXDescription=wire[:-8])))
            clock.return_value = 10.0 + chat.receipt_timeout / 2
            self.assertIsNone(chat.poll())
            del rows[-2]
            clock.return_value = 10.0 + chat.receipt_timeout + 0.1
            with self.assertRaisesRegex(ValueError, "无法唯一核对"):
                chat.poll()
        button.press.assert_called_once_with()

    def test_switch_and_existing_draft(self):
        self.chat.last = _signature(self.turns)
        self.editor.set_text("unsent user text")
        with self.assertRaisesRegex(ValueError, "草稿"):
            self.chat.send("result")
        self.assertEqual(self.editor.get("AXValue"), "unsent user text")
        self.turns[0] = ("user", "Different conversation")
        with self.assertRaisesRegex(ValueError, "绑定"):
            self.chat.send("result")

    def test_send_confirms_once_through_collapsed_and_repainted_older_rows(self):
        window, chat = ChatWindow(), MacChat()
        chat.ax, chat.window, chat.marker = window.api, window.window, "[Local Desk test]"
        window.user(chat.marker + "\n连接")
        window.model("开场")
        window.user("早先的问题")
        window.model('{"tool":"write","args":{"path":"old.txt","content":"旧指令"}}')
        window.user("最近的问题")
        window.model("最近的回答")
        pane = window.editor.get("AXParent").get("AXParent")
        chat.last = _signature(_turns(pane))
        rows = window.rows.children.copy()
        send = next(b for b in pane.children if b.text("AXIdentifier") == "send_button")
        receipt = "本机的新问题"
        def submit():
            window.editor.set_text("")
            window.rows.children.clear()  # First snapshot during the native redraw.
        send.press = Mock(side_effect=submit)
        def repaint(_):
            if not window.rows.children:
                window.rows.children[:] = [rows[0], *rows[-2:]]
                window.user(receipt)
        with patch("localdesk.mac_chat.time.sleep", side_effect=repaint):
            self.assertTrue(chat.send(receipt))
        send.press.assert_called_once_with()
        # The omitted older rows return with changed text before the next poll.
        posted = window.rows.children[-1]
        rows[1] = response(Node("AXStaticText", AXDescription="重绘的开场"))
        window.rows.children[:] = rows + [posted]
        window.model("新问题的回答")
        with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 2]):
            self.assertIsNone(chat.poll())
            self.assertEqual(chat.poll(), "新问题的回答")
            self.assertIsNone(chat.poll())

    def test_slow_outgoing_receipt_still_requires_two_matching_samples(self):
        sent = "只发送一次的问题"
        baseline = self.turns + [(role, f"历史消息 {n}") for n in range(44) for role in ("user", "assistant")]
        complete = baseline + [("user", sent), ("assistant", "回答已出现")]
        foreign = [("user", "其他聊天"), *complete[1:]]
        for second in (complete, baseline, foreign):
            with self.subTest(second_sample=second[-1], same_chat=second is not foreign):
                chat = MacChat()
                chat.marker, chat.ax, chat.last = self.chat.marker, self.chat.ax, _signature(baseline)
                editor = Node("AXTextArea", AXValue="")
                button = Node("AXButton", AXIdentifier="send_button", AXEnabled=True)
                button.press = Mock()
                pane = Node("AXGroup", button)
                chat._view = Mock(side_effect=[(editor, self.pane, baseline), (editor, self.pane, baseline),
                                               (editor, pane, baseline), (editor, pane, complete), (editor, pane, second)])
                # Both post-click AX reads take longer than the original eight-second window.
                with patch("localdesk.mac_chat.time.monotonic", side_effect=[0, 0, 9, 18]), \
                        patch("localdesk.mac_chat.time.sleep"):
                    if second is complete:
                        self.assertTrue(chat.send(sent))
                        self.assertEqual(chat.posted_user, _signature(complete, len(baseline) + 1))
                    else:
                        with self.assertRaisesRegex(ValueError, "已点击发送一次"):
                            chat.send(sent)
                        self.assertIsNone(chat.posted_user)
                self.assertEqual(chat._view.call_count, 5)
                button.press.assert_called_once_with()

    def test_changed_bound_chat_cannot_confirm_outgoing_even_if_text_matches(self):
        chat = self.chat
        chat.last = _signature(self.turns)
        send = Node("AXButton", AXIdentifier="send_button", AXEnabled=True)
        send.press = Mock()
        enabled = Node("AXGroup", send)
        changed = [("user", "another conversation"), *self.turns, ("user", "sent")]
        chat._view.side_effect = [(self.editor, self.pane, self.turns), (self.editor, self.pane, self.turns),
                                  (self.editor, enabled, self.turns), (self.editor, enabled, changed)]
        with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 2, 12]), \
                self.assertRaisesRegex(ValueError, "已点击发送一次"):
            chat.send("sent")
        send.press.assert_called_once_with()
        self.assertIsNone(chat.posted_user)

    def test_post_waits_for_the_same_windows_composer_to_be_rebuilt(self):
        for missing in ("editor", "selector"):
            with self.subTest(missing=missing):
                window, chat = ChatWindow(), MacChat()
                chat.ax, chat.window, chat.marker = window.api, window.window, "[Local Desk test]"
                window.user(chat.marker + "\n连接")
                window.model("已连接")
                pane = window.editor.get("AXParent").get("AXParent")
                chat.last = _signature(_turns(pane))
                button = next(n for n in pane.children if n.text("AXIdentifier") == "send_button")
                button.press = Mock(wraps=button.press)
                selector = next(n for n in pane.children if n.text("AXIdentifier") == "tab_stop_model_selector")
                removable = window.editor.get("AXParent") if missing == "editor" else selector
                original_index = pane.children.index(removable)
                def repaint(_):
                    if wait.call_count == 1:
                        pane.children.remove(removable)  # Between the first and second receipt samples.
                    elif wait.call_count == 2:
                        pane.children.insert(original_index, removable)
                with patch("localdesk.mac_chat.time.sleep", side_effect=repaint) as wait, \
                        patch("localdesk.mac_chat.time.monotonic", side_effect=range(100)):
                    self.assertTrue(chat.send("新的用户消息"))
                    self.assertEqual(wait.call_count, 3)  # Two fresh consecutive samples after the gap.
                button.press.assert_called_once_with()
                self.assertEqual(_turns(pane)[-1], ("user", "新的用户消息"))

    def test_missing_composer_wait_preserves_timeout_and_window_boundaries(self):
        for event, reason in (("timeout", "已点击发送一次"), ("switch", "主窗口已更换"), ("minimize", "最小化"),
                              ("sheet", "弹窗"), ("two editors", "标准主窗口")):
            with self.subTest(event=event):
                window, chat = ChatWindow(), MacChat()
                chat.ax, chat.window, chat.marker = window.api, window.window, "[Local Desk test]"
                window.user(chat.marker + "\n连接")
                window.model("已连接")
                pane = window.editor.get("AXParent").get("AXParent")
                chat.last = _signature(_turns(pane))
                button = next(n for n in pane.children if n.text("AXIdentifier") == "send_button")
                original_press = button.press
                def submit():
                    original_press()
                    pane.children.remove(window.editor.get("AXParent"))
                button.press = Mock(side_effect=submit)
                def change(_):
                    if event == "switch":
                        window.api.app.attrs["AXMainWindow"] = Node("AXWindow")
                    elif event == "minimize":
                        window.window.attrs["AXMinimized"] = True
                    elif event == "sheet":
                        window.window.attrs["AXSheets"] = [Node("AXSheet")]
                    elif event == "two editors":
                        pane.children.extend([Node("AXTextArea"), Node("AXTextArea")])
                with patch("localdesk.mac_chat.time.monotonic", side_effect=[0, 0, 1, 8]), \
                        patch("localdesk.mac_chat.time.sleep", side_effect=change) as wait, self.assertRaisesRegex(ValueError, reason):
                    chat.send("新的用户消息")
                button.press.assert_called_once_with()
                self.assertEqual(wait.call_count, 1)
                self.assertIsNone(chat.posted_user)

    def test_five_entry_list_receipt_and_fast_java_read_through_ax_redraw(self):
        names = [f"sample-{n}.xlsx" for n in range(1, 6)]
        listing = {"tool": "list", "args": {"path": "sheets"}}
        read = json.dumps({"tool": "read", "args": {"path": "DemoWorkbookBuilder.java"}})
        payload = json.dumps({"result": {"tool": "list", "path": "sheets", "entries": [
            {"name": name, "type": "file"} for name in names],
            "truncated": False}}, ensure_ascii=False)
        for variation in ("plain", "previous request", "posted result", "moving rows", "combined"):
            with self.subTest(variation=variation):
                window, chat = ChatWindow(), MacChat()
                chat.ax, chat.window, chat.marker = window.api, window.window, "[Local Desk test]"
                window.user(chat.marker + "\n连接")
                window.model("已连接")
                window.user("较早的问题")
                window.model("较早的回答")
                window.user("列出目录，再读 Java 文件")
                window.model(json.dumps(listing))
                pane = window.editor.get("AXParent").get("AXParent")
                chat.last = _signature(_turns(pane))
                send = next(b for b in pane.children if b.text("AXIdentifier") == "send_button")
                old_rows = window.rows.children[2:4]
                def submit():
                    wire = window.editor.text("AXValue")
                    window.editor.set_text("")
                    if variation in ("previous request", "combined"):
                        window.rows.children[-1] = response(Node("AXStaticText", AXValue=
                            "```json\n" + json.dumps(listing, indent=2, sort_keys=True) + "\n```\n"))
                    if variation in ("posted result", "combined"):
                        wire = "\n" + json.dumps(json.loads(wire), indent=2, sort_keys=True) + "\n"
                    window.user(wire)
                    window.model(read)  # The next completed answer is already visible at the first receipt sample.
                send.press = Mock(side_effect=submit)
                def redraw(_):
                    if variation in ("moving rows", "combined"):
                        if old_rows[0] in window.rows.children:
                            del window.rows.children[2:4]
                        else:
                            window.rows.children[2:2] = old_rows
                with patch("localdesk.mac_chat.time.monotonic", side_effect=range(100)), \
                        patch("localdesk.mac_chat.time.sleep", side_effect=redraw):
                    self.assertTrue(chat.send(payload))
                    self.assertIsNone(chat.poll())
                    redraw(0)
                    self.assertEqual(chat.poll(), read)
                    chat.check_tool_turn()
                    self.assertIsNone(chat.poll())
                send.press.assert_called_once_with()

    def test_xlsx_directory_delivery_then_java_read_approval_in_the_desk(self):
        window, native = ChatWindow(), MacChat()
        native.settle_seconds = 0.01
        listing = {"tool": "list", "args": {"path": "sheets"}}
        java_name = "DemoWorkbookBuilder.java"
        java = "// Synthetic workbook builder\nclass DemoWorkbookBuilder {}\n"
        read = {"tool": "read", "args": {"path": java_name}}
        filenames = [f"synthetic-{n}.xlsx" for n in range(1, 6)]
        pane = window.editor.get("AXParent").get("AXParent")
        button = next(b for b in pane.children if b.text("AXIdentifier") == "send_button")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sheets").mkdir()
            for filename in filenames:
                (root / "sheets" / filename).write_bytes(b"\0synthetic binary")
            (root / java_name).write_bytes(java.encode("utf-8"))
            with DeskServer(Engine(root, {}), root, {}) as desk, \
                    patch.object(engine_module, "_open_regular_file", wraps=engine_module._open_regular_file) as opens:
                desktop = DesktopBridge(desk, factory=lambda: native, interval=0.005)
                def until(fetch):
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline:
                        value = fetch()
                        if value:
                            return value
                        time.sleep(0.005)
                    self.fail("expected desk state did not appear")
                try:
                    with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api):
                        key = desk.dispatch("/api/bridge/start", {"kind": "mac", "question": "列出表格名，再读取 Java 源码"})["id"]
                    def pending(tool):
                        preview = desk.dispatch("/api/bridge/status", {"bridge": key}).get("preview")
                        return preview if preview and preview["tool"] == tool else None
                    def cards():
                        return [m for m in desk.dispatch("/api/chat/history", {})["messages"] if m["role"] == "tool"]
                    def accept_text():
                        wire = json.loads(window.editor.text("AXValue"))
                        window.editor.set_text("")
                        if "entries" in wire["result"]:
                            window.rows.children[-1] = response(Node("AXStaticText", AXValue=
                                "```json\n" + json.dumps(listing, indent=2) + "\n```\n"))
                            window.user(json.dumps(wire, sort_keys=True, indent=2) + "\n")
                            window.model(json.dumps(read))
                        else:
                            window.user(json.dumps(wire))
                            window.model("已读取合成 Java 源码。")
                    button.press = Mock(side_effect=accept_text)
                    window.model(json.dumps(listing))
                    first = until(lambda: pending("list"))
                    result = desk.dispatch("/api/execute", {"id": first["id"]})["result"]
                    self.assertEqual(sorted(entry["name"] for entry in result["entries"]), filenames)
                    second = until(lambda: pending("read"))
                    self.assertEqual([(c["tool"], c["state"], c.get("delivery")) for c in cards()],
                                     [("list", "executed", "delivered"), ("read", "pending", None)])
                    self.assertIn(java_name, second["title"] + second["detail"])
                    self.assertEqual(button.press.call_count, 1)
                    actual = desk.dispatch("/api/execute", {"id": second["id"]})["result"]
                    self.assertEqual(actual["text"], java)
                    until(lambda: desk.dispatch("/api/chat/history", {})["can_send"])
                    self.assertEqual([(c["tool"], c["delivery"]) for c in cards()],
                                     [("list", "delivered"), ("read", "delivered")])
                    self.assertEqual(button.press.call_count, 2)
                    self.assertEqual({call.args[2] for call in opens.call_args_list}, {java_name})
                finally:
                    desktop.close()

    def test_structured_receipt_refuses_changed_requests_results_and_stale_copies(self):
        request = '{"tool":"list","args":{"path":"."}}'
        payload = '{"result":{"entries":[{"name":"a.xlsx"}],"truncated":false}}'
        question = "先列出目录"
        for variant in ("wrong request", "extra prose", "changed filename", "changed type", "duplicate key",
                        "different user", "stale copy"):
            with self.subTest(variant=variant):
                window, chat = ChatWindow(), MacChat()
                chat.ax, chat.window, chat.marker = window.api, window.window, "[Local Desk test]"
                window.user(chat.marker + "\n连接")
                window.model("已连接")
                window.user(question)
                window.model(request)
                pane = window.editor.get("AXParent").get("AXParent")
                chat.last = _signature(_turns(pane))
                button = next(b for b in pane.children if b.text("AXIdentifier") == "send_button")
                def submit():
                    wire = window.editor.text("AXValue")
                    window.editor.set_text("")
                    if variant in ("wrong request", "extra prose"):
                        altered = request.replace('"."', '"src"') if variant == "wrong request" else request + "\n这是一个例子"
                        window.rows.children[-1] = response(Node("AXStaticText", AXValue=altered))
                    elif variant == "stale copy":
                        # A previous copy and the real pending exchange are visible in the same chat.
                        window.user(wire)
                        window.model("旧答复")
                        window.user(question)
                        window.model(json.dumps(json.loads(request), indent=2))
                    wire = {"changed filename": wire.replace("a.xlsx", "a.xlsx "),
                            "changed type": wire.replace("false", "0"),
                            "duplicate key": wire.replace('"truncated":', '"truncated":true,"truncated":'),
                            "different user": "这是另一人输入的消息"}.get(variant, wire)
                    window.user(wire)
                    window.model('{"tool":"read","args":{"path":"DemoWorkbookBuilder.java"}}')
                button.press = Mock(side_effect=submit)
                with patch("localdesk.mac_chat.time.monotonic", side_effect=range(100)), \
                        patch("localdesk.mac_chat.time.sleep"), self.assertRaises(ValueError):
                    chat.send(payload)
                button.press.assert_called_once_with()
                self.assertIsNone(chat.posted_user)

    def test_changed_chat_before_press_and_duplicate_anchor_after_press(self):
        for before_press in (True, False):
            with self.subTest(before_press=before_press):
                chat = MacChat()
                chat.marker, chat.ax = self.chat.marker, self.chat.ax
                editor = Node("AXTextArea", AXValue="")
                send = Node("AXButton", AXIdentifier="send_button", AXEnabled=True)
                send.press = Mock()
                enabled = Node("AXGroup", send)
                recent = [("user", "最近的提问"), ("assistant", "重复的回执")]
                baseline = self.turns + recent
                chat.last = _signature(baseline)
                # A repeated exchange might even have the exact wanted text after it.
                ambiguous = baseline + [("user", "sent"), ("assistant", "旧回答")] + recent
                chat._view = Mock(side_effect=[
                    (editor, self.pane, baseline), (editor, self.pane, baseline),
                    (editor, enabled, [("user", "不同会话")] if before_press else baseline),
                    (editor, enabled, ambiguous)])
                with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 2, 12]), self.assertRaises(ValueError):
                    chat.send("sent")
                self.assertEqual(send.press.call_count, 0 if before_press else 1)
                self.assertIsNone(chat.posted_user)

    def test_read_only_pair_and_resume_survive_prefix_virtualization_skip_offline_tools(self):
        window, chat = ChatWindow(), MacChat()
        prompt, reply = "独立的配对消息 X13\n完整说明", "已配对 X13"
        window.user("[Local Desk hidden]\n旧项目")
        window.model('{"tool":"list","args":{}}')
        window.user(prompt)
        window.model(reply)
        window.editor.set_text("尚未发送的草稿")
        pane = window.editor.get("AXParent").get("AXParent")
        send = next(b for b in pane.children if b.text("AXIdentifier") == "send_button")
        send.press = Mock(wraps=send.press)
        with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                patch("localdesk.mac_chat.time.sleep"):
            chat.pair(prompt, reply)
            marker = chat.marker
            self.assertNotIn(prompt, marker)
            self.assertNotIn(reply, marker)
            del window.rows.children[:2]  # The original opening is no longer exposed.
            self.assertIsNone(chat.poll())
            self.assertFalse(chat.send("后续提问", wait_for_draft=True))
            self.assertEqual(window.editor.text("AXValue"), "尚未发送的草稿")
            chat.stop()
            window.user("断开时")
            window.model('{"tool":"write","args":{"path":"old.txt","content":"旧指令"}}')
            resumed = MacChat()
            resumed.resume(marker)
            self.assertIsNone(resumed.poll())
            send.press.assert_not_called()
            window.editor.set_text("")
            self.assertTrue(resumed.send("后续提问"))
            send.press.assert_called_once_with()
        latest = '{"tool":"list","args":{"path":"src"}}'
        window.model(latest)
        with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 2]):
            self.assertIsNone(resumed.poll())
            self.assertEqual(resumed.poll(), latest)
            self.assertIsNone(resumed.poll())
        resumed.check_tool_turn()
        del window.rows.children[:2]
        with self.assertRaisesRegex(ValueError, "配对"):
            resumed.check_tool_turn()

    def test_batch_envelopes_canonicalize_and_match_quoted_results(self):
        batch_req = [{"tool": "list", "args": {"path": "."}}, {"tool": "read", "args": {"path": "README.md"}}]
        compact_req = json.dumps(batch_req, separators=(",", ":"))
        pretty_req = "```json\n" + json.dumps(batch_req, indent=2, sort_keys=True) + "\n```"
        self.assertEqual(_turn_key(("assistant", compact_req)), _turn_key(("assistant", pretty_req)))

        echoed = '{"tool":"read","args":{"path":"secret.txt"}}'
        batch_res = {"results": [
            {"result": {"tool": "list", "entries": [{"name": "README.md", "type": "file"}]}},
            {"result": {"tool": "read", "path": "README.md", "text": echoed}},
        ]}
        compact_res = json.dumps(batch_res, separators=(",", ":"))
        pretty_res = "\n" + json.dumps(batch_res, indent=2, sort_keys=True) + "\n"
        nbsp_res = compact_res + "&nbsp;"
        self.assertEqual(_turn_key(("user", compact_res)), _turn_key(("user", pretty_res)))
        self.assertTrue(_quotes_posted_result(compact_res, echoed))
        self.assertTrue(_quotes_posted_result(pretty_res, echoed))
        self.assertTrue(_quotes_posted_result(nbsp_res, echoed))
        self.assertFalse(_quotes_posted_result(compact_res, '{"tool":"read","args":{"path":"other.txt"}}'))

    def test_selected_feedback_button_still_recognizes_response_actions(self):
        for ident in ("thumb-up-selected", "thumb-down-selected"):
            with self.subTest(ident=ident):
                children = [
                    Node("AXButton", AXIdentifier=ident),
                    Node("AXButton", AXIdentifier="copy-button", AXDescription="Localized copy"),
                ]
                self.assertTrue(_response_actions(children))

    def test_pair_requires_unique_exact_latest_completed_exchange(self):
        prompt, reply = "配对问题 478", "确认 478"
        for case in ("wrong user", "user newline", "wrong answer", "internal whitespace", "duplicate",
                     "later turns", "streaming", "incomplete tail"):
            with self.subTest(case=case):
                window, chat = ChatWindow(), MacChat()
                posted = {"wrong user": prompt + " 其他", "user newline": prompt + "\n"}.get(case, prompt)
                window.user(posted)
                if case == "streaming":
                    window.rows.children.append(Node("AXRow", Node("AXStaticText", AXValue=reply)))
                else:
                    answer = {"wrong answer": "说明：" + reply, "internal whitespace": "确认  478"}.get(case, reply)
                    window.model(answer)
                if case == "duplicate":
                    window.user(prompt)
                    window.model(reply)
                if case == "later turns":
                    window.user("与配对无关")
                    window.model("后来的回答")
                if case == "incomplete tail":
                    window.rows.children.append(Node("AXRow", Node("AXStaticText", AXValue="尚未完成")))
                with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                        patch("localdesk.mac_chat.time.sleep"), self.assertRaises(ValueError):
                    chat.pair(prompt, reply)
                self.assertIsNone(chat.marker)
                self.assertIsNone(chat.last)

    def test_pair_ignores_only_native_acknowledgement_layout_whitespace_during_redraw(self):
        prompt, reply = "请回复本次配对码\nGLD-107", "GLD-107"
        window, chat = ChatWindow(), MacChat()
        window.user(prompt)
        window.model(reply + "\n")

        def redraw(_):
            window.rows.children[-1] = response(Node("AXStaticText", AXValue=" \t" + reply + "\r\n"))

        with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                patch("localdesk.mac_chat.time.sleep", side_effect=redraw):
            chat.pair(prompt, reply)
            marker = chat.marker
            window.rows.children[-1] = response(Node("AXStaticText", AXValue=reply))
            self.assertIsNone(chat.poll())
            chat.stop()
            chat.resume(marker)
            self.assertIsNone(chat.poll())

    def test_rejects_attachment_and_selected_task_mode(self):
        chips = Node("AXGroup", Node("AXButton", AXDescription="移除附件"))
        with self.assertRaisesRegex(ValueError, "附件"):
            _check_composer(chips, {"移除附件"}, empty=False)
        with self.assertRaisesRegex(ValueError, "普通聊天"):
            _check_composer(Node("AXGroup", Node("AXRadioButton", AXIdentifier="chat-input-mode-assign",
                                                 AXValue=1)), set(), empty=True)
        with self.assertRaisesRegex(ValueError, "附件"):
            _check_composer(Node("AXGroup", Node("AXButton", AXIdentifier="send_button")), set(), empty=True)

    def test_ambiguous_submission_never_retries(self):
        send = Node("AXButton", AXIdentifier="send_button", AXEnabled=True)
        send.press = Mock()
        enabled = Node("AXGroup", send)
        self.chat.last = _signature(self.turns)
        changed = [*self.turns, ("user", "unrelated message")]
        self.chat._view.side_effect = [(self.editor, self.pane, self.turns),
                                      (self.editor, self.pane, self.turns),
                                      (self.editor, enabled, self.turns), (self.editor, enabled, changed)]
        with self.assertRaisesRegex(ValueError, "预期不同"):
            self.chat.send("result")
        send.press.assert_called_once_with()

    def test_project_intro_in_opening_or_later_native_turn(self):
        question = "介绍下这个项目是做什么的？"
        context = {"path": "README.md", "excerpt": "# 温控仪 🧊\n```text\n冷柜温度\n```\n编号 e\u0301"}
        for ask_in_desk in (True, False):
            with self.subTest(ask_in_desk=ask_in_desk):
                window, chat = ChatWindow(), MacChat()
                prompt = instructions([], context=context, question=question if ask_in_desk else "")
                with patch("localdesk.mac_chat.sys.platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api):
                    chat.start(prompt.replace("\n", "\r\n"))
                posted = _turns(window.editor.get("AXParent").get("AXParent"))
                self.assertEqual(posted, [("user", chat.marker + "\n" + prompt)])
                if not ask_in_desk:
                    window.model("已连接工作台。")
                    with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 2]):
                        self.assertIsNone(chat.poll())
                        self.assertEqual(chat.poll(), "已连接工作台。")
                    window.user(question)  # User types in the bound Gemini conversation.
                    self.assertIsNone(chat.poll())
                answer = "README.md 说明该项目用于监测冷柜温度。"
                window.model(answer)
                with patch("localdesk.mac_chat.time.monotonic", side_effect=[3, 4]):
                    self.assertIsNone(chat.poll())
                    self.assertEqual(chat.poll(), answer)
                    self.assertIsNone(chat.poll())
                self.assertEqual(window.editor.get("AXValue"), "")

    def test_prefilled_start_keeps_existing_draft(self):
        window, chat = ChatWindow(), MacChat()
        window.editor.set_text("尚未发送的请求")
        with patch("localdesk.mac_chat.sys.platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api):
            with self.assertRaisesRegex(ValueError, "草稿"):
                chat.start("工作台工具说明")
        self.assertEqual(window.editor.get("AXValue"), "尚未发送的请求")
        self.assertFalse(window.rows.children)

    def test_missing_or_application_placeholder_at_start(self):
        window = ChatWindow()
        app = window.api.app
        for main in (None, app):
            with self.subTest(main=main):
                app.attrs["AXMainWindow"] = main
                chat = MacChat()
                with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                        patch("localdesk.mac_chat._composer") as composer:
                    with self.assertRaisesRegex(ValueError, "解锁 Mac.*可见的空白聊天"):
                        chat.start("test")
                    composer.assert_not_called()
                self.assertIsNone(chat.window)
                self.assertIsNone(chat.ax)

    def test_bound_window_replaced_or_minimized(self):
        for state in ("replaced", "minimized"):
            with self.subTest(state=state):
                window, chat = ChatWindow(), MacChat()
                with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api):
                    chat.start("test")
                if state == "replaced":
                    window.api.app.attrs["AXMainWindow"] = window.api.app
                else:
                    window.window.attrs["AXMinimized"] = True
                with self.assertRaisesRegex(ValueError, "已绑定的 Gemini 主窗口已更换、关闭或最小化"):
                    chat.poll()

    def test_missing_reply_and_obsolete_tool_never_consume_a_later_question(self):
        first = self.turns[0]
        self.chat.posted_user = _signature([first])
        self.turns[:] = [first, ("user", "后来提出的问题"), ("assistant", "后来的回答")]
        with self.assertRaisesRegex(ValueError, "上一问"):
            self.chat.poll()
        self.turns.insert(1, ("assistant", '{"tool":"run","args":{"task":"test"}}'))
        with patch("localdesk.mac_chat.time.monotonic", side_effect=[1, 2]):
            self.assertIsNone(self.chat.poll())
            with self.assertRaisesRegex(ValueError, "工具请求已失效"):
                self.chat.poll()
        self.assertIsNone(self.chat.last)

    def test_posted_question_must_still_match_the_verified_native_user_row(self):
        self.chat.last = _signature(self.turns)
        sent = ("user", "本机送出的提问")
        self.chat.posted_user = _signature([*self.turns, sent])
        self.turns.extend([("user", "另一个提问"), ("assistant", "另一个回答")])
        with self.assertRaisesRegex(ValueError, "核对"):
            self.chat.poll()

    def test_backlogged_local_answer_then_native_tool_and_answer_reach_correct_turns(self):
        window, native = ChatWindow(), MacChat()
        native.settle_seconds = 0.01
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "note.txt").write_text("example", encoding="utf-8")
            with DeskServer(Engine(root, {}), root, {}) as desk:
                desktop = DesktopBridge(desk, factory=lambda: native, interval=0.005)
                def wait(predicate):
                    deadline = time.monotonic() + 4
                    while time.monotonic() < deadline:
                        if predicate():
                            return
                        time.sleep(0.01)
                    self.fail("desktop chat did not reach the expected turn")
                try:
                    with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX",
                                                                         return_value=window.api):
                        started = desk.dispatch("/api/bridge/start", {"kind": "mac", "question": "本机问题 A"})
                    key = started["id"]
                    desk.dispatch("/api/policy", {"mode": "read"})
                    window.model("A 的回答")
                    window.user("原窗口问题 B")
                    window.model('{"tool":"read","args":{"path":"note.txt"}}')
                    pane = window.editor.get("AXParent").get("AXParent")
                    wait(lambda: len(_turns(pane)) == 5)
                    posted = _turns(pane)[-1]
                    self.assertEqual(posted[0], "user")
                    self.assertEqual(json.loads(posted[1])["result"]["text"], "example")
                    window.model("B 的回答")
                    wait(lambda: desk.dispatch("/api/chat/history", {})["can_send"])
                    history = desk.dispatch("/api/chat/history", {})["messages"]
                    self.assertEqual([m["role"] for m in history], ["user", "assistant", "tool", "assistant"])
                    self.assertEqual([m["text"] for m in history if m["role"] == "assistant"],
                                     ["A 的回答", "B 的回答"])
                    # A workbench follow-up after the native round still anchors to itself.
                    desk.dispatch("/api/chat/send", {"bridge": key, "id": "q-c", "text": "本机追问 C"})
                    wait(lambda: _turns(pane)[-1][0] == "user" and
                         _turns(pane)[-1][1] == "本机追问 C")
                    window.model("C 的回答")
                    wait(lambda: desk.dispatch("/api/chat/history", {})["can_send"])
                    self.assertEqual(desk.dispatch("/api/chat/history", {})["messages"][-1]["text"], "C 的回答")
                    desk.dispatch("/api/bridge/stop", {"bridge": key})
                finally:
                    desktop.close()


if __name__ == "__main__":
    unittest.main()
