import unittest
from unittest.mock import Mock, patch

from localdesk.mac_chat import MacChat, _check_composer, _signature, _turns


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


if __name__ == "__main__":
    unittest.main()
