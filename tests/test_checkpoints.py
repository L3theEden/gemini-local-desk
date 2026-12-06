import hashlib
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localdesk.engine import Engine


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.engine = Engine(self.root)

    def execute(self, tool, **args):
        public, plan = self.engine.preview({"tool": tool, "args": args})
        return self.engine.execute(plan)

    def undo(self, result):
        public, plan = self.engine.preview_undo(result["checkpoint_id"])
        self.assertFalse(public["conflict"])
        return self.engine.execute(plan)

    def test_byte_exact_crlf_edit_undo_and_new_file_parent_cleanup(self):
        original = b"first\r\nvalue = 1\r\nlast\r\n"
        target = self.root / "a.py"
        target.write_bytes(original)
        if os.name == "posix":
            target.chmod(0o754)
        edit = self.execute("edit", path="a.py", edits=[{"old_text": "value = 1", "new_text": "value = 2"}])
        new = self.execute("write", path="new/deep/b.py", content="hello\n")
        changed = self.engine.changed_files()
        self.assertEqual({item["path"] for item in changed}, {"a.py", "new/deep/b.py"})
        self.assertEqual((changed[0]["added"], changed[0]["removed"]), (1, 1))
        self.undo(new)
        self.assertFalse((self.root / "new").exists())
        self.undo(edit)
        self.assertEqual(hashlib.sha256(target.read_bytes()).digest(), hashlib.sha256(original).digest())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o754)
        self.assertEqual(self.engine.changed_files(), [])
        with self.assertRaisesRegex(ValueError, "已撤销"):
            self.engine.preview_undo(edit["checkpoint_id"])

    def test_external_edit_requires_review_and_rechecks_reviewed_version(self):
        target = self.root / "a.py"
        target.write_text("original\n", encoding="utf-8")
        result = self.execute("write", path="a.py", content="agent\n")
        target.write_text("user\n", encoding="utf-8")
        public, plan = self.engine.preview_undo(result["checkpoint_id"])
        self.assertTrue(public["conflict"])
        self.assertIn("user", public["detail"])
        self.assertEqual(target.read_text(encoding="utf-8"), "user\n")
        target.write_text("new user edit\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "又有变化"):
            self.engine.execute(plan)
        self.assertEqual(target.read_text(encoding="utf-8"), "new user edit\n")
        public, reviewed = self.engine.preview_undo(result["checkpoint_id"])
        self.assertTrue(public["conflict"])
        result = self.engine.execute(reviewed)
        self.assertEqual(result["reverted_files"], ["a.py"])
        self.assertEqual(target.read_text(encoding="utf-8"), "original\n")

    def test_reverse_order_rollback_rebases_restored_file_identity(self):
        target = self.root / "a.txt"
        target.write_bytes(b"0")
        first = self.execute("write", path="a.txt", content="1")
        second = self.execute("write", path="a.txt", content="2")
        public, _ = self.engine.preview_undo(first["checkpoint_id"])
        self.assertTrue(public["conflict"])
        self.undo(second)
        self.undo(first)
        self.assertEqual(target.read_bytes(), b"0")

    def test_move_binary_and_remove_restore_exact_bytes_without_overwrite(self):
        data = b"\x00\xff\r\n\x80binary"
        source = self.root / "asset.bin"
        source.write_bytes(data)
        move = self.execute("move", src="asset.bin", dst="images/deep/asset.bin")
        self.assertFalse(source.exists())
        self.assertEqual((self.root / "images/deep/asset.bin").read_bytes(), data)
        remove = self.execute("remove", path="images/deep/asset.bin")
        self.assertFalse((self.root / "images/deep/asset.bin").exists())
        self.undo(remove)
        self.undo(move)
        self.assertEqual(source.read_bytes(), data)
        self.assertFalse((self.root / "images").exists())
        (self.root / "occupied.bin").write_bytes(b"keep")
        with self.assertRaisesRegex(ValueError, "目标已存在"):
            self.execute("move", src="asset.bin", dst="occupied.bin")
        self.assertEqual((self.root / "occupied.bin").read_bytes(), b"keep")

    def test_move_source_change_rolls_back_just_published_destination(self):
        source = self.root / "a.txt"
        source.write_text("original", encoding="utf-8")
        _, plan = self.engine.preview({"tool": "move", "args": {"src": "a.txt", "dst": "new/deep/a.txt"}})
        unlink = self.engine._unlink_file

        def change_source(operation):
            if operation.path == "a.txt":
                source.write_text("external", encoding="utf-8")
            return unlink(operation)

        with patch.object(self.engine, "_unlink_file", side_effect=change_source):
            with self.assertRaisesRegex(ValueError, "变化"):
                self.engine.execute(plan)
        self.assertEqual(source.read_text(encoding="utf-8"), "external")
        self.assertFalse((self.root / "new").exists())
        self.assertEqual(self.engine.checkpoint_overview(), [])

    def test_snapshot_budget_fails_before_file_changes(self):
        target = self.root / "a.txt"
        target.write_bytes(b"before")
        self.engine._checkpoints.budget = 10
        with self.assertRaisesRegex(ValueError, "快照预算"):
            self.execute("write", path="a.txt", content="after")
        self.assertEqual(target.read_bytes(), b"before")
        self.assertEqual(self.engine.checkpoint_overview(), [])

    def test_failed_multi_path_undo_preserves_new_external_source_edit(self):
        source = self.root / "source.txt"
        source.write_text("original", encoding="utf-8")
        result = self.execute("move", src="source.txt", dst="destination.txt")
        _, undo = self.engine.preview_undo(result["checkpoint_id"])
        restore = self.engine._restore_state

        def fail_later(path, desired, current):
            if path == "destination.txt":
                source.write_text("external edit during undo", encoding="utf-8")
                raise OSError("synthetic inverse failure")
            return restore(path, desired, current)

        with patch.object(self.engine, "_restore_state", side_effect=fail_later):
            with self.assertRaises(OSError):
                self.engine.execute(undo)
        self.assertEqual(source.read_text(encoding="utf-8"), "external edit during undo")
        self.assertEqual((self.root / "destination.txt").read_text(encoding="utf-8"), "original")

    def test_empty_snapshots_count_toward_capacity(self):
        self.engine._checkpoints.budget = 700
        first = self.execute("write", path="a", content="")
        with self.assertRaisesRegex(ValueError, "快照预算"):
            self.execute("write", path="b", content="")
        self.assertFalse((self.root / "b").exists())
        # Undoing releases stored memory, active count, and baseline/head buffers so later edits can proceed.
        self.undo(first)
        self.assertEqual(self.engine.checkpoint_usage()["used_bytes"], 0)
        self.assertEqual(self.engine.checkpoint_usage()["count"], 0)
        self.assertEqual(self.engine._checkpoints.baseline, {})
        self.assertEqual(self.engine._checkpoints.head, {})
        self.assertEqual(self.engine._checkpoints._stats_cache, {})
        self.execute("write", path="b", content="")
        self.assertTrue((self.root / "b").exists())

    def test_diff_hunks_include_true_line_numbers(self):
        target = self.root / "many.txt"
        target.write_text("".join(f"line {i}\n" for i in range(1, 101)), encoding="utf-8")
        public, _ = self.engine.preview({"tool": "edit", "args": {"path": "many.txt", "edits": [
            {"old_text": "line 90\n", "new_text": "changed 90\n"}]}})
        rows = [line for hunk in public["hunks"] for line in hunk["lines"]]
        self.assertEqual(next(line["old_lineno"] for line in rows if line["kind"] == "remove"), 90)
        self.assertEqual(next(line["new_lineno"] for line in rows if line["kind"] == "add"), 90)

    def test_private_link_hardlink_and_directory_paths_are_rejected(self):
        for path in (".env", "id_rsa", "../outside"):
            for tool in ("move", "remove"):
                args = {"src": path, "dst": "safe"} if tool == "move" else {"path": path}
                with self.assertRaises((ValueError, OSError)):
                    self.engine.preview({"tool": tool, "args": args})
        (self.root / "folder").mkdir()
        with self.assertRaises(ValueError):
            self.execute("remove", path="folder")
        source = self.root / "safe"
        source.write_bytes(b"keep")
        if os.name == "posix":
            (self.root / "linked").symlink_to(source)
            os.link(source, self.root / "hardlinked")
            for path in ("safe", "linked", "hardlinked"):
                with self.assertRaises((ValueError, OSError)):
                    self.execute("remove", path=path)

    def test_undo_does_not_follow_replaced_parent_and_keeps_unrelated_new_files(self):
        result = self.execute("write", path="new/deep/a.txt", content="agent")
        (self.root / "new/deep/keep.txt").write_text("user", encoding="utf-8")
        self.undo(result)
        self.assertEqual((self.root / "new/deep/keep.txt").read_text(encoding="utf-8"), "user")
        if os.name == "posix":
            result = self.execute("write", path="new/deep/a.txt", content="agent")
            (self.root / "new").rename(self.root / "original")
            (self.root / "new").symlink_to(self.root / "original", target_is_directory=True)
            with self.assertRaises((ValueError, OSError)):
                self.engine.preview_undo(result["checkpoint_id"])


if __name__ == "__main__":
    unittest.main()
