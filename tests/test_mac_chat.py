import unittest
from unittest.mock import Mock, patch
from types import SimpleNamespace

from localdesk.mac_chat import MacChat, _check_composer, _signature, _turns
from localdesk.protocol import instructions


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


if __name__ == "__main__":
    unittest.main()
