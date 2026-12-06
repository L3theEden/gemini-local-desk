"""Management operations preserve journal bounds and private storage boundaries."""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localdesk import workspaces
from localdesk.engine import Engine
from localdesk.server import DeskServer
from localdesk.workspaces import WorkspaceStore


class WorkspaceManageSafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "current"
        self.other = self.base / "other"
        self.root.mkdir()
        self.other.mkdir()
        self.store = WorkspaceStore(self.other, self.base / "state")
        self.journal = self.store.begin_session("web")
        self.journal.record({"id": "m1", "role": "user", "text": "saved message"})
        self.journal.archive()
        self.other_records = self.store.workspace_dir
        self.store.open_workspace(self.root)

    def original_records(self):
        return {path: path.read_bytes() for path in self.other_records.rglob("*") if path.is_file()}

    def assert_records_unchanged(self, original):
        self.assertEqual({path: path.read_bytes() for path in original}, original)

    def test_forget_preflights_unknown_contents_before_removing_any_records(self):
        unknown = self.other_records / "sessions" / "unknown-directory"
        unknown.mkdir(mode=0o700)
        original = self.original_records()
        with self.assertRaisesRegex(ValueError, "异常记录"):
            self.store.forget(str(self.other))
        self.assert_records_unchanged(original)
        unknown.rmdir()
        unknown_file = self.other_records / "unknown.txt"
        unknown_file.write_text("not a Desk record", encoding="utf-8")
        unknown_file.chmod(0o600)
        original = self.original_records()
        with self.assertRaisesRegex(ValueError, "未知"):
            self.store.forget(str(self.other))
        self.assert_records_unchanged(original)

    @unittest.skipIf(os.name == "nt", "symlink creation requires elevation on Windows")
    def test_forget_never_follows_a_workspace_directory_link(self):
        target = str(self.base / "outside-project")
        outside = self.base / "outside-records"
        outside.mkdir(mode=0o700)
        sessions = outside / "sessions"
        sessions.mkdir(mode=0o700)
        meta = outside / "meta.json"
        meta.write_text(json.dumps({"path": target}), encoding="utf-8")
        meta.chmod(0o600)
        victim = sessions / "valuable.jsonl"
        victim.write_text("must remain", encoding="utf-8")
        victim.chmod(0o600)
        identifier = hashlib.sha256(os.fsencode(target)).hexdigest()[:24]
        (self.other_records.parent / identifier).symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "停止移除"):
            self.store.forget(target)
        self.assertEqual(victim.read_text(encoding="utf-8"), "must remain")
        self.assertTrue(meta.is_file())

    @unittest.skipIf(os.name == "nt", "symlink creation requires elevation on Windows")
    def test_forget_rejects_linked_session_directory_and_record_before_deletion(self):
        sessions = self.other_records / "sessions"
        moved = self.base / "moved-sessions"
        sessions.rename(moved)
        sessions.symlink_to(moved, target_is_directory=True)
        meta_bytes = (self.other_records / "meta.json").read_bytes()
        with self.assertRaisesRegex(ValueError, "不安全"):
            self.store.forget(str(self.other))
        self.assertEqual((self.other_records / "meta.json").read_bytes(), meta_bytes)
        self.assertTrue((moved / self.journal.path.name).is_file())
        sessions.unlink()
        moved.rename(sessions)
        outside = self.base / "outside.txt"
        outside.write_text("must remain", encoding="utf-8")
        (sessions / "z-linked.jsonl").symlink_to(outside)
        original = self.original_records()
        with self.assertRaisesRegex(ValueError, "异常记录"):
            self.store.forget(str(self.other))
        self.assert_records_unchanged(original)
        self.assertEqual(outside.read_text(encoding="utf-8"), "must remain")

    @unittest.skipUnless(os.name == "posix", "POSIX private-directory permissions")
    def test_forget_rejects_nonprivate_directory_and_file_before_deletion(self):
        original = self.original_records()
        for path, permissions in ((self.other_records, 0o755),
                                  (self.other_records / "sessions", 0o755),
                                  (self.journal.path, 0o644)):
            with self.subTest(path=path):
                original_permissions = path.stat().st_mode & 0o777
                path.chmod(permissions)
                try:
                    with self.assertRaises(ValueError):
                        self.store.forget(str(self.other))
                    self.assert_records_unchanged(original)
                finally:
                    path.chmod(original_permissions)

    def test_rename_preserves_120_unicode_characters_across_reload(self):
        self.store.open_workspace(self.other)
        title = "中" * 119 + "文"
        self.store.rename(self.journal.id, title)
        restarted = WorkspaceStore(self.other, self.base / "state")
        self.assertEqual(restarted.history(self.journal.id)["session"]["title"], title)

    def test_rename_near_session_limit_rejects_without_changing_journal(self):
        self.store.open_workspace(self.other)
        limit = 1600
        raw = self.journal.path.read_bytes()
        event = {"event": "renamed", "title": "original", "padding": ""}
        encoded = (json.dumps(event) + "\n").encode("utf-8")
        target_size = limit - workspaces._ARCHIVE_RESERVE - 20
        event["padding"] = "x" * (target_size - len(raw) - len(encoded))
        self.journal.path.write_bytes(raw + (json.dumps(event) + "\n").encode("utf-8"))
        original = self.journal.path.read_bytes()
        with patch.object(workspaces, "MAX_SESSION_BYTES", limit):
            self.assertEqual(self.store.history(self.journal.id)["session"]["title"], "original")
            with self.assertRaisesRegex(ValueError, "原记录已保留"):
                self.store.rename(self.journal.id, "a new title")
            self.assertEqual(self.journal.path.read_bytes(), original)
            self.assertEqual(self.store.history(self.journal.id)["session"]["title"], "original")

    def test_rename_normalizes_line_breaks_and_damaged_unicode(self):
        self.store.open_workspace(self.other)
        self.store.rename(self.journal.id, "one\r\ntwo\ud800")
        self.assertEqual(self.store.history(self.journal.id)["session"]["title"], "one  two?")
        # Hand-edited journals can also contain escaped, unpaired surrogates.
        with self.journal.path.open("ab") as stream:
            stream.write((json.dumps({"event": "renamed", "title": "bad\ud800title"}) + "\n").encode("utf-8"))
        self.assertEqual(self.store.history(self.journal.id)["session"]["title"], "bad?title")

    def test_deleted_completed_manual_history_stays_deleted_after_new_batch_or_switch(self):
        for next_action in ("batch", "switch"):
            with self.subTest(next_action=next_action):
                state = self.base / ("server-state-" + next_action)
                desk = DeskServer(Engine(self.root), self.root, state_dir=state)
                self.addCleanup(desk.server_close)
                request = json.dumps([{"tool": "list", "args": {"path": "."}}] * 2)
                desk.dispatch("/api/preview", {"text": request})
                journal = desk.manual_bridge.chat.journal
                desk.dispatch("/api/sessions/delete", {"id": journal.id})
                self.assertFalse(journal.path.exists())
                if next_action == "batch":
                    desk.dispatch("/api/preview", {"text": request})
                else:
                    desk.dispatch("/api/workspace/switch", {"path": str(self.other)})
                self.assertFalse(journal.path.exists())


if __name__ == "__main__":
    unittest.main()
