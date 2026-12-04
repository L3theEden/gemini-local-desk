import json
import plistlib
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace

from localdesk.mac_chat import MacChat, _check_composer, _signature, _turns
from localdesk.mac_ax import _localized_labels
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
                         _turns(pane)[-1][1].endswith("\n\n本机追问 C"))
                    window.model("C 的回答")
                    wait(lambda: desk.dispatch("/api/chat/history", {})["can_send"])
                    self.assertEqual(desk.dispatch("/api/chat/history", {})["messages"][-1]["text"], "C 的回答")
                    desk.dispatch("/api/bridge/stop", {"bridge": key})
                finally:
                    desktop.close()


if __name__ == "__main__":
    unittest.main()
