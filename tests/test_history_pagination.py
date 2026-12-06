"""History windows must traverse the saved transcript exactly once."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localdesk import workspaces
from localdesk.workspaces import WorkspaceStore


class HistoryPaginationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        root = base / "project"
        root.mkdir()
        self.store = WorkspaceStore(root, base / "state")

    def journal(self, count, text="saved message"):
        journal = self.store.begin_session("web")
        for index in range(count):
            journal.record({"id": str(index), "role": "assistant", "text": text})
        return journal

    def all_pages(self, identifier):
        before, messages, cursors = 0, [], []
        while True:
            page = self.store.history(identifier, before=before)
            self.assertTrue(page["read_only"])
            self.assertFalse(page["can_send"])
            self.assertIsNone(page["bridge"])
            self.assertEqual(page["state"], "archived")
            self.assertLessEqual(len(page["messages"]), 80)
            messages = page["messages"] + messages
            before = page["next_before"]
            if before is None:
                return messages, cursors
            self.assertGreater(before, 0)
            if cursors:
                self.assertLess(before, cursors[-1])
            cursors.append(before)

    def test_boundary_sizes_have_no_missing_or_duplicate_messages(self):
        for count in (0, 1, 79, 80, 81, 100, 159, 160, 161, 200, 241):
            with self.subTest(count=count):
                journal = self.journal(count)
                journal.archive()
                original = journal.path.read_bytes()
                full = self.store.history(journal.id)
                self.assertNotIn("next_before", full)
                self.assertEqual(full["total"], count)
                self.assertEqual([row["id"] for row in full["messages"]],
                                 [str(index) for index in range(count)])
                newest = self.store.history(journal.id, before=0)
                self.assertEqual(newest["messages"], full["messages"][max(0, count - 80):])
                messages, cursors = self.all_pages(journal.id)
                self.assertEqual(messages, full["messages"])
                self.assertEqual(len({row["id"] for row in messages}), count)
                self.assertEqual(cursors, list(range(count - 80, 0, -80)))
                self.assertEqual(journal.path.read_bytes(), original)

    def test_cursor_is_an_exclusive_index_and_survives_newer_rows(self):
        journal = self.journal(200)
        newest = self.store.history(journal.id, before=0)
        self.assertEqual(newest["next_before"], 120)
        for index in range(200, 210):
            journal.record({"id": str(index), "role": "assistant", "text": "newer"})
        older = self.store.history(journal.id, before=newest["next_before"])
        self.assertEqual([row["id"] for row in older["messages"]],
                         [str(index) for index in range(40, 120)])
        self.assertEqual(older["next_before"], 40)
        oldest = self.store.history(journal.id, before=older["next_before"])
        self.assertEqual([row["id"] for row in oldest["messages"]], [str(index) for index in range(40)])
        self.assertIsNone(oldest["next_before"])
        self.assertEqual(oldest["messages"] + older["messages"] + newest["messages"],
                         self.store.history(journal.id)["messages"][:200])

    def test_invalid_cursor_types_are_rejected_and_large_index_is_bounded(self):
        journal = self.journal(100)
        for before in (-1, True, False, 1.0, "80", [], {}):
            with self.subTest(before=before):
                self.assertRaisesRegex(ValueError, "分页参数", self.store.history, journal.id, before=before)
        newest = self.store.history(journal.id, before=0)
        self.assertEqual(self.store.history(journal.id, before=10**30), newest)
        one = self.store.history(journal.id, before=1)
        self.assertEqual([row["id"] for row in one["messages"]], ["0"])
        self.assertIsNone(one["next_before"])

    def test_truncated_journal_pages_only_saved_messages_without_modifying_them(self):
        # Exercise the real bounded journal using a small synthetic byte cap.
        with patch.object(workspaces, "MAX_SESSION_BYTES", 32 * 1024):
            journal = self.journal(240, text="x" * 100)
            self.assertTrue(journal.exhausted)
            self.assertLessEqual(journal.path.stat().st_size, 32 * 1024)
            original = journal.path.read_bytes()
            full = self.store.history(journal.id)
            self.assertTrue(full["truncated"])
            self.assertGreater(full["total"], 80)
            self.assertLess(full["total"], 240)
            messages, _ = self.all_pages(journal.id)
            self.assertEqual(messages, full["messages"])
            self.assertEqual(journal.path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
