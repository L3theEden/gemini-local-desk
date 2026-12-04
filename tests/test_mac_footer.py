import plistlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localdesk.mac_ax import _localized_labels
from localdesk.mac_chat import MacChat
if __package__:
    from .test_mac_chat import ChatWindow, Node
else:
    from test_mac_chat import ChatWindow, Node


PREFIX = "我们不会将组织的对话内容用于改进模型。"
BODY = "Gemini 是一款 AI 工具，其回答未必正确无误。"
ORG = PREFIX + " " + BODY
REGIONAL = "Gemini 是一款 AI 工具，其回答（包括与人相关的信息）未必正确无误。"
PRIVACY = "你的隐私权与 Gemini"
ENTERPRISE = "我们不会将贵组织的对话内容用于改进模型。Gemini 显示的信息（包括与人相关的信息）不一定准确，请注意核查。"


def footer_row(text, *children):
    # Shape recorded from the Mac app's synthetic-chat AX transcript. Substitute
    # the complete organization label reported by the user in the same leaf.
    return Node("AXRow", Node("AXCell", Node("AXGroup", Node("AXGroup", *children, AXDescription=text))))


class MacFooterTests(unittest.TestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Contents/Resources/zh_CN.lproj/App.strings"
            path.parent.mkdir(parents=True)
            path.write_bytes(plistlib.dumps({
                "GENERAL_DISCLAIMER_MESSAGE_VIEW_ENTERPRISE_DISCLAIMER_PREFIX": PREFIX,
                "GENERAL_DISCLAIMER_MESSAGE_VIEW_MESSAGE_O18_DEFAULT": BODY,
                "GENERAL_DISCLAIMER_MESSAGE_VIEW_MESSAGE_O18_EEA_CH_GB_AFFLICATED": REGIONAL + "[" + PRIVACY + "](%@)",
                "ENTERPRISE_TOS_V15_FOOTER": ENTERPRISE + "[" + PRIVACY + "](https://example.test/privacy)",
                "SOME_OTHER_BANNER": "无关通知",
            }, fmt=plistlib.FMT_BINARY))
            self.labels = _localized_labels(tmp, ("zh-Hans",))[1]

    def connect(self, window, method):
        chat = MacChat()
        window.api.footer_labels = self.labels
        with patch.object(sys, "platform", "darwin"), patch("localdesk.mac_chat.MacAX", return_value=window.api), \
                patch("localdesk.mac_chat.time.sleep"):
            if method == "pair":
                chat.pair(self.prompt, "GLD-SYNTH")
            else:
                chat.resume(self.marker)
        return chat

    def window(self):
        window = ChatWindow()
        self.marker = "[Local Desk " + "ab" * 10 + "]"
        self.prompt = self.marker + "\n合成项目"
        window.user(self.prompt)
        window.model("GLD-SYNTH")
        return window

    def test_pair_and_resume_skip_complete_localized_organization_footer(self):
        for method in ("pair", "resume"):
            for text in (ORG, PREFIX + "\n" + BODY, PREFIX + " " + REGIONAL + PRIVACY, ENTERPRISE + PRIVACY):
                with self.subTest(method=method, text=text):
                    window = self.window()
                    window.rows.children.extend((footer_row(text), Node("AXRow", Node("AXCell"))))
                    self.assertIsNone(self.connect(window, method).poll())

    def test_unknown_tail_and_controls_remain_unconfirmed(self):
        for method in ("pair", "resume"):
            for row in (footer_row(PREFIX), footer_row(PRIVACY), footer_row(REGIONAL), footer_row(ORG + " 还在生成其他内容"),
                        footer_row("无关通知"), footer_row(ORG, Node("AXButton", AXTitle="继续"))):
                with self.subTest(method=method, row=row):
                    window = self.window()
                    window.rows.children.extend((row, Node("AXRow", Node("AXCell"))))
                    with self.assertRaisesRegex(ValueError, "未确认"):
                        self.connect(window, method)

    def test_conflicting_footer_attributes_remain_unconfirmed(self):
        for method in ("pair", "resume"):
            for depth in range(4):
                for key in ("AXDescription", "AXValue", "AXTitle"):
                    with self.subTest(method=method, depth=depth, key=key):
                        window = self.window()
                        row = node = footer_row(ORG)
                        for _ in range(depth):
                            node = node.children[0]
                        node.attrs[key] = "仍在生成"
                        window.rows.children.append(row)
                        with self.assertRaisesRegex(ValueError, "未确认"):
                            self.connect(window, method)

    def test_complete_footer_cannot_mask_generation(self):
        for method in ("pair", "resume"):
            with self.subTest(method=method):
                window = self.window()
                window.rows.children.append(footer_row(ORG))
                pane = window.editor.get("AXParent").get("AXParent")
                pane.children.append(Node("AXButton", AXTitle="停止回答", AXEnabled=True))
                with self.assertRaisesRegex(ValueError, "仍在生成"):
                    self.connect(window, method)
