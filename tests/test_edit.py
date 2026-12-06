import os
import tempfile
import unittest
from pathlib import Path

from localdesk.engine import Engine, MAX_FILE


class ExactEditTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "notes.md"
        self.engine = Engine(self.root, {})

    def preview(self, old, new, path="notes.md"):
        return self.engine.preview({"tool": "edit", "args": {"path": path,
                                    "edits": [{"old_text": old, "new_text": new}]}})

    def test_multiple_edits_match_one_original_and_commit_together(self):
        before = "\ufeff标题\r\n甲一\r\n乙二\r\n"
        self.file.write_bytes(before.encode())
        edits = [{"old_text":"乙二\n", "new_text":"甲一\n"},
                 {"old_text":"甲一\n", "new_text":"乙二\n"}]
        preview, plan = self.engine.preview({"tool":"edit", "args":{"path":"notes.md","edits":edits}})
        self.assertIn("乙二", preview["detail"])
        self.assertEqual(self.file.read_bytes(), before.encode())
        edits[0]["new_text"] = "篡改提议"
        self.engine.execute(plan)
        self.assertEqual(self.file.read_bytes(), "\ufeff标题\r\n乙二\r\n甲一\r\n".encode())

    def test_invalid_batch_never_applies_an_earlier_edit(self):
        before = b"alpha beta\n"
        self.file.write_bytes(before)
        good = {"old_text":"alpha", "new_text":"one"}
        for invalid in ({"old_text":"absent","new_text":"two"}, {"old_text":"pha b","new_text":"two"},
                        {"old_text":"one","new_text":"two"}, {"old_text":"beta"},
                        {"old_text":"beta", "new_text":"two", "unexpected": True}, good):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.engine.preview({"tool":"edit","args":{"path":"notes.md","edits":[good,invalid]}})
            self.assertEqual(self.file.read_bytes(), before)
        for fields in ({"edits":[]}, {"edits":[good]*33}, {"edits":[good],**good}):
            with self.assertRaises(ValueError):
                self.engine.preview({"tool":"edit","args":{"path":"notes.md",**fields}})
        with self.assertRaisesRegex(ValueError, "单处修改也写成一项"):
            self.engine.preview({"tool": "edit", "args": {"path": "notes.md", **good}})

    def test_preview_then_atomic_edit_keeps_unmatched_bytes_and_newline_style(self):
        original = "\ufeff# 记录\r\n前言\n策略：公开\r\n状态：准备中\r\n备注 🧊"
        self.file.write_bytes(original.encode())
        old, new = "策略：公开\r\n状态：准备中", "策略：公开\r\n状态：已完成"
        public, plan = self.preview(old, new)
        self.assertEqual(self.file.read_bytes(), original.encode())
        self.assertIn("-状态：准备中\r\n", public["detail"])
        self.assertIn("+状态：已完成\r\n", public["detail"])
        result = self.engine.execute(plan)
        expected = original.replace(old, new).encode()
        self.assertEqual(self.file.read_bytes(), expected)
        self.assertEqual((result["path"], result["bytes_written"]), ("notes.md", len(expected)))
        self.assertTrue(result["checkpoint_id"])
        self.assertEqual(list(self.root.iterdir()), [self.file])

    def test_empty_replacement_can_remove_a_file_body(self):
        self.file.write_bytes(b"single line")
        public, plan = self.preview("single line", "")
        self.assertIn("No newline at end of file", public["detail"])
        self.engine.execute(plan)
        self.assertEqual(self.file.read_bytes(), b"")

    def test_non_unique_absent_empty_and_unchanged_inputs_leave_file_alone(self):
        original = b"aaa\r\nspot\r\nspot\r\n"
        self.file.write_bytes(original)
        for old, new in [("aa", "b"), ("spot", "here"), ("", "here"), ("aaa", "aaa"),
                         ("aaa \n", "xxx"), ("missing", ""), (None, "xxx"), ("aaa", None),
                         ("aaa", "\x00"), ("aaa", "\ud800")]:
            with self.subTest(old=repr(old), new=repr(new)), self.assertRaises(ValueError):
                self.preview(old, new)
        self.assertEqual(self.file.read_bytes(), original)
        with self.assertRaises(ValueError):
            self.preview("old", "new", "new.md")
        self.assertFalse((self.root / "new.md").exists())
        # Diagnostic error includes occurrence count and line numbers for faster model recovery.
        with self.assertRaisesRegex(ValueError, r"出现 2 次.*第 2、3 行"):
            self.preview("spot", "here")
        self.file.write_text("aaa\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, r"出现 2 次.*第 1、1 行"):
            self.preview("aa", "bb")
        self.file.write_text("alpha\nbeta = 1\ngamma\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, r"第 2 行附近"):
            self.preview("beta = 1\nmissing_line", "beta = 2\n")

    def test_input_and_result_byte_limits(self):
        self.file.write_bytes(b"a" * (MAX_FILE - 1) + b"!")
        with self.assertRaises(ValueError):
            self.preview("!", "🧊")
        for old, new in [("a" * (MAX_FILE + 1), ""), ("!", "a" * (MAX_FILE + 1))]:
            with self.assertRaises(ValueError):
                self.preview(old, new)
        _, plan = self.preview("!", "?")
        self.engine.execute(plan)
        self.assertEqual(self.file.stat().st_size, MAX_FILE)

    def test_concurrent_change_after_preview_does_not_overwrite_newer_content(self):
        self.file.write_text("alpha beta gamma", encoding="utf-8")
        _, plan = self.preview("beta", "β")
        self.file.write_text("alpha beta moved", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "变化"):
            self.engine.execute(plan)
        self.assertEqual(self.file.read_text(encoding="utf-8"), "alpha beta moved")

    def test_large_line_count_diff_stays_local_and_keeps_line_numbers(self):
        for newline in ("\n", "\r\n"):
            with self.subTest(newline=newline):
                before = "".join(f"row {i}{newline}" for i in range(3000))
                self.file.write_bytes(before.encode())
                public, plan = self.preview("row 1651\n", "changed\n")
                self.assertIn("@@ -1649,7 +1649,7 @@", public["detail"])
                self.assertIn(f"-row 1651{newline}+changed{newline}", public["detail"])
                self.assertLess(len(public["detail"]), 220)
                self.engine.execute(plan)
                self.assertEqual(self.file.read_bytes(), before.replace("row 1651", "changed").encode())

    def test_reuses_workspace_and_regular_file_guards(self):
        (self.root / ".env").write_text("old", encoding="utf-8")
        for path in (".env", "../notes.md"):
            with self.assertRaises(ValueError):
                self.preview("old", "new", path)
        self.file.write_bytes(b"old\x00content")
        with self.assertRaises(ValueError):
            self.preview("old", "new")
        if os.name == "posix":
            (self.root / "link").symlink_to(self.file)
            with self.assertRaises(ValueError):
                self.preview("old", "new", "link")


if __name__ == "__main__":
    unittest.main()
