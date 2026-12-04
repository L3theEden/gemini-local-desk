import os
import tempfile
import unittest
from pathlib import Path

from localdesk.engine import Engine, MAX_READ


class BatchReadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.desk = Engine(self.root, {})

    def batch(self, files):
        return self.desk.preview({"tool": "read", "args": {"files": files}})

    def test_batch_read_previews_all_files_and_preserves_their_order(self):
        for name in ("first", "second"):
            (self.root / name).write_bytes(b"one\ntwo\n")
        files = [{"path": "second", "start": 2}, "first", "absent"]
        preview, plan = self.batch(files)
        self.assertIn("批量读取", preview["title"])
        actual = self.desk.execute(plan)
        self.assertEqual(actual["read_count"], 2)
        self.assertEqual([row["path"] for row in actual["files"]], ["second", "first", "absent"])
        self.assertEqual(actual["files"][0]["text"], "two\n")
        for field, value in (("path", "first"), ("start", 1), ("limit", 10), ("offset_bytes", 0)):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "只接受 files"):
                self.desk.preview({"tool": "read", "args": {"files": files, field: value}})

    def test_old_batch_tool_name_has_no_engine_entry(self):
        with self.assertRaisesRegex(ValueError, "未知工具"):
            self.desk.preview({"tool": "read_many", "args": {"files": ["first"]}})

    def test_one_preview_pins_each_file_and_missing_files_stay_missing(self):
        for name in ("first", "second"):
            (self.root / name).write_bytes(b"one\ntwo\n")
        preview, plan = self.batch([{"path": "first", "start": 2}, "second", "absent"])
        for name in ("first", "second", "absent"):
            self.assertIn(name, preview["detail"])
        (self.root / "absent").write_text("appeared after approval", encoding="utf-8")
        (self.root / "new").write_text("replaced", encoding="utf-8")
        os.replace(self.root / "new", self.root / "second")
        rows = self.desk.execute(plan)["files"]
        self.assertEqual([r["path"] for r in rows], ["first", "second", "absent"])
        self.assertEqual(rows[0]["text"], "two\n")
        self.assertIn("变化", rows[1]["error"])
        self.assertIn("不存在", rows[2]["error"])

    def test_total_text_budget_and_utf8_continuation_for_each_file(self):
        source = "short\n" + "茶🌊" * 6000
        names = ["one", "two", "three"]
        for name in names:
            (self.root / name).write_bytes(source.encode())
        rows = self.desk.execute(self.batch([{"path": name, "start": 2} for name in names])[1])["files"]
        self.assertLessEqual(sum(len(r["text"].encode()) for r in rows), MAX_READ)
        for r in rows:
            self.assertTrue(r["line_truncated"])
            request = {"path": r["path"], "offset_bytes": r["next_offset_bytes"], "version": r["version"]}
            rest = self.desk.execute(self.desk.preview({"tool": "read", "args": request})[1])
            self.assertEqual("short\n" + r["text"] + rest["text"], source)

    def test_invalid_ranges_and_paths_and_binary_file(self):
        for files in [[], ["a"] * 9, ["../escape"], [".env"], [{"path": "x", "limit": True}],
                      [{"tool": "command"}], [{"path": "x", "start": 0}], [None], ["a", "secret.key"]]:
            with self.subTest(files=files), self.assertRaises(ValueError):
                self.batch(files)
        (self.root / "binary").write_bytes(b"a\x00b")
        self.assertIn("二进制", self.desk.execute(self.batch(["binary"])[1])["files"][0]["error"])

    def test_directory_pages_sort_before_slicing_and_hide_private_paths(self):
        for name in ["z.md", "B.md", "a.md", ".hidden.md", "private.pem"]:
            (self.root / name).touch()
        (self.root / "src").mkdir()
        def page(offset):
            return self.desk.execute(self.desk.preview({"tool": "list", "args": {"offset": offset, "limit": 2}})[1])
        first = page(0)
        second = page(first["next_offset"])
        self.assertEqual([v["name"] for v in first["entries"] + second["entries"]], ["src", "a.md", "B.md", "z.md"])
        self.assertFalse(first["scan_truncated"] or second["truncated"])
        self.assertIsNone(second["next_offset"])
        self.assertEqual(page(4)["entries"], [])
