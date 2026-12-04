import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace

from localdesk.mac_chat import MacChat, _check_composer, _signature, _turns
from localdesk.protocol import instructions
from localdesk.desktop import DesktopBridge
from localdesk.engine import Engine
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
        self.api = SimpleNamespace(app=Node("AXApplication", AXMainWindow=self.window), attachment_labels=set())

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

    def test_switch_and_existing_draft(self):
        self.chat.last = _signature(self.turns)
        self.editor.set_text("unsent user text")
        with self.assertRaisesRegex(ValueError, "草稿"):
            self.chat.send("result")
        self.assertEqual(self.editor.get("AXValue"), "unsent user text")
        self.turns[0] = ("user", "Different conversation")
        with self.assertRaisesRegex(ValueError, "绑定"):
            self.chat.send("result")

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
                         _turns(pane)[-1][1].endswith("\n\n本机追问 C"))
                    window.model("C 的回答")
                    wait(lambda: desk.dispatch("/api/chat/history", {})["can_send"])
                    self.assertEqual(desk.dispatch("/api/chat/history", {})["messages"][-1]["text"], "C 的回答")
                    desk.dispatch("/api/bridge/stop", {"bridge": key})
                finally:
                    desktop.close()


if __name__ == "__main__":
    unittest.main()
