import json
import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from localdesk import attachments, handoff
from localdesk.chat import Chat
from localdesk.engine import Engine


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.engine = Engine(self.root)
        (self.root / "localdesk").mkdir()
        (self.root / "localdesk" / "relay.py").write_text("answer = 42\n", encoding="utf-8")
        (self.root / "README.md").write_bytes("# 项目\n启动步骤\n".encode("utf-8"))
        (self.root / ".env").write_text("SECRET=x", encoding="utf-8")
        (self.root / "id_rsa").write_text("SECRET=x", encoding="utf-8")

    def test_suggestions_filter_secrets_and_support_relative_prefix(self):
        self.assertIn({"path": "localdesk/relay.py", "type": "file"}, attachments.suggest(self.engine, "rel")["entries"])
        self.assertEqual(attachments.suggest(self.engine, "localdesk/rel")["entries"], [{"path": "localdesk/relay.py", "type": "file"}])
        self.assertEqual(attachments.suggest(self.engine, ".env")["entries"], [])
        self.assertEqual(attachments.suggest(self.engine, "id_rsa")["entries"], [])

    def test_windows_file_probe_falls_back_to_the_independently_safe_reader(self):
        original = self.engine.preview
        def windows_probe(request):
            if request["tool"] == "list":
                raise ValueError("父目录必须是普通目录。")
            return original(request)
        with patch.object(self.engine, "preview", side_effect=windows_probe):
            self.assertEqual(attachments.prepare(self.engine, ["README.md"])[0]["text"], "# 项目\n启动步骤\n")
            with self.assertRaises(ValueError):
                attachments.prepare(self.engine, [".env"])

    def test_references_inline_exact_file_lines_and_directory_children(self):
        refs = attachments.prepare(self.engine, ["README.md", "localdesk"])
        self.assertEqual((refs[0]["start"], refs[0]["end"], refs[0]["text"]), (1, 2, "# 项目\n启动步骤\n"))
        self.assertEqual(refs[1]["entries"][0]["name"], "relay.py")
        wire = attachments.compose("总结启动步骤", refs_data=refs)
        self.assertIn('"path":"README.md"', wire)
        self.assertIn("启动步骤", wire)
        text = "  保留\n原话  "
        self.assertEqual(attachments.compose(text), text)
        self.assertIn('"reverted_files":["a.py"]', attachments.compose(text, reverted_files=["a.py"]))

    def test_caps_and_line_continuation_are_truthful(self):
        for name in ("a.txt", "b.txt", "c.txt"):
            (self.root / name).write_text("你好abc\n" * 9000, encoding="utf-8")
        refs = attachments.prepare(self.engine, ["a.txt", "b.txt", "c.txt"])
        self.assertLessEqual(sum(len(item["text"].encode()) for item in refs), 32768)
        for item in refs:
            self.assertLessEqual(len(item["text"].encode()), 16384)
            self.assertTrue(item["truncated"])
            if "\n" in item["text"]:
                self.assertEqual(item["next_start"], item["text"].count("\n") + 1)
            else:
                self.assertIsNone(item["next_start"])
            self.assertEqual(item["next_offset_bytes"], len(item["text"].encode()))

    def test_secret_binary_traversal_and_links_fail_before_send(self):
        (self.root / "binary").write_bytes(b"\0")
        for name in (".env", "id_rsa", "../outside", "binary"):
            with self.assertRaises((ValueError, OSError), msg=name):
                attachments.prepare(self.engine, [name])
        with self.assertRaises(ValueError):
            attachments.prepare(self.engine, ["README.md"] * 6)
        if os.name != "nt":
            (self.root / "linked").symlink_to(self.root / "README.md")
            with self.assertRaises((ValueError, OSError)):
                attachments.prepare(self.engine, ["linked"])

    def test_escaped_json_overhead_and_directory_entries_respect_total_budget(self):
        for index in range(5):
            (self.root / f"quoted{index}.txt").write_bytes(('"\\\t\r\n' * 7000).encode())
        refs = attachments.prepare(self.engine, [f"quoted{index}.txt" for index in range(5)])
        self.assertLessEqual(len(json.dumps(refs, ensure_ascii=False, separators=(",", ":")).encode()), 32768)
        self.assertTrue(all(item["text"] for item in refs))
        self.assertTrue(all(item["truncated"] for item in refs))
        directory = self.root / "many"
        directory.mkdir()
        for index in range(130):
            (directory / f"entry{index}.txt").write_text("x", encoding="utf-8")
        listing = attachments.prepare(self.engine, ["many"])[0]
        self.assertEqual(len(listing["entries"]), 100)
        self.assertEqual(listing["next_offset"], 100)

    def test_typed_protected_mentions_are_blocked_without_reading_or_treating_email_as_path(self):
        for text in ("读取 @.env", "@id_rsa", "看 (@./.env)", "`@secrets.json`", "读取 @../outside",
                     "检查 @.vscode/launch.json", "读取 @/etc/passwd"):
            with self.assertRaises(ValueError, msg=text):
                attachments.validate_mentions(text)
        for text in ("mail user@example.com", "读 @README.md", "看 @src/app.py。", "联系 @alice", "查看 @.",
                     "样式 @media(max-width:768px)", "泛型 @List<String>", "装饰器 @dataclass @Override"):
            attachments.validate_mentions(text)


class HandoffTests(unittest.TestCase):
    def test_only_verified_results_and_first_and_recent_goals_enter_handoff(self):
        chat = Chat()
        chat.start("最初目标")
        chat._append("user", "中间目标")
        chat._append("user", "最近目标")
        for tool, state, result in (
            ("read", "executed", {"tool": "read", "path": "a.py", "text": "code"}),
            ("read", "error", {"tool": "read", "path": "secret.py", "error": "failed"}),
            ("command", "executed", {"tool": "command", "exit_code": 7, "cwd": ".", "output": "x" * 32000}),
        ):
            row = chat.begin_tool(tool)
            chat.finish_tool(row, state, tool, result, json.dumps({"result": result}))
        packet = handoff.build(chat, [{"path": "a.py", "added": 2, "deleted": 1}], "继续修复测试")
        self.assertEqual(packet["context"]["user_goals"], ["最初目标", "中间目标", "最近目标"])
        self.assertEqual(packet["context"]["read_paths"], ["a.py"])
        self.assertEqual(packet["context"]["latest_command"]["exit_code"], 7)
        self.assertEqual(packet["context"]["changed_files"][0]["added"], 2)
        self.assertNotIn("x" * 500, packet["summary"])
        self.assertIn("继续修复测试", packet["summary"])

    def test_latest_failed_command_supersedes_success_and_removal_stats_are_retained(self):
        chat = Chat()
        for state, exit_code in (("executed", 0), ("error", 7)):
            result = {"tool": "command", "exit_code": exit_code, "output": "log"}
            row = chat.begin_tool("command")
            chat.finish_tool(row, state, "test", result, json.dumps({"result": result}))
        packet = handoff.build(chat, [{"path": "a.py", "added": 3, "removed": 2}])
        self.assertEqual(packet["context"]["latest_command"]["exit_code"], 7)
        self.assertEqual(packet["context"]["latest_command"]["status"], "error")
        self.assertEqual(packet["context"]["changed_files"][0]["removed"], 2)

    def test_handoff_separates_assistant_conclusion_from_local_facts_json(self):
        chat = Chat()
        chat.start("核对配置")
        chat._append("assistant", "初步推断是端口配置冲突。")
        packet = handoff.build(chat)
        self.assertEqual(packet["context"]["last_conclusion"], "初步推断是端口配置冲突。")
        self.assertIn("【上一场助手结论摘录（仅供参考，以本机实测为准）】", packet["summary"])
        facts_section = packet["summary"].split("【上一场助手结论摘录")[0]
        self.assertNotIn("初步推断是端口配置冲突", facts_section)


if __name__ == "__main__":
    unittest.main()
