"""Session, workspace-record and manual-batch journaling management."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from localdesk.engine import Engine
from localdesk.server import DeskServer, RequestError


def batch(*items):
    return json.dumps([{"tool": tool, "args": args} for tool, args in items])


class WorkspaceManageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "project"
        self.other = self.base / "gone"
        self.state = self.base / "state"
        self.root.mkdir()
        self.other.mkdir()
        (self.root / "a.md").write_text("alpha", encoding="utf-8")
        self.desk = DeskServer(Engine(self.root), self.root, state_dir=self.state)
        self.addCleanup(self.desk.server_close)

    def api(self, route, **body):
        return self.desk.dispatch("/api/" + route, body)

    def sessions(self):
        return {item["id"]: item for item in self.api("workspaces")["sessions"]}

    def test_manual_batches_journal_their_own_sessions(self):
        reply = self.api("preview", text=batch(("read", {"path": "a.md"}), ("list", {"path": "."})))
        self.assertEqual(reply["state"], "done")
        first, = [item for item in self.api("workspaces")["sessions"] if item["kind"] == "manual"]
        self.assertFalse(first["archived"])

        self.api("preview", text=batch(("read", {"path": "a.md"}), ("read", {"path": "a.md"})))
        sessions = self.sessions()
        self.assertTrue(sessions[first["id"]]["archived"])
        history = self.api("sessions/history", id=first["id"])
        rows = [row for row in history["messages"] if row["role"] == "tool"]
        self.assertEqual([row["tool"] for row in rows], ["read", "list"])
        self.assertEqual(history["session"]["kind"], "manual")

    def test_forget_removes_noncurrent_workspace_records(self):
        import hashlib
        import os
        self.api("workspace/switch", path=str(self.other))
        self.api("preview", text=batch(("list", {"path": "."}), ("list", {"path": "."})))
        self.api("workspace/switch", path=str(self.root))
        key = hashlib.sha256(os.fsencode(str(self.other))).hexdigest()[:24]
        record_dir = self.state / "workspaces" / key
        self.assertTrue((record_dir / "sessions").is_dir())
        reply = self.api("workspaces/forget", path=str(self.other))
        self.assertEqual(reply["removed_sessions"], 1)
        self.assertFalse(record_dir.exists())
        names = [item["path"] for item in reply["workspaces"]]
        self.assertNotIn(str(self.other), names)
        # The live workspace refuses removal, and a mismatched record never deletes.
        self.assertRaisesRegex(RequestError, "当前项目", self.api, "workspaces/forget", path=str(self.root))
        decoy = self.state / "workspaces" / hashlib.sha256(os.fsencode(str(self.base / "decoy"))).hexdigest()[:24]
        decoy.mkdir(parents=True, mode=0o700)
        (decoy / "meta.json").write_bytes(b'{"path": "/somewhere/else"}')
        (decoy / "meta.json").chmod(0o600)
        self.assertRaisesRegex(RequestError, "不匹配", self.api, "workspaces/forget", path=str(self.base / "decoy"))
        self.assertTrue(decoy.is_dir())

    def manual_session(self):
        self.api("preview", text=batch(("list", {"path": "."}), ("list", {"path": "."})))
        return next(item["id"] for item in self.api("workspaces")["sessions"] if item["kind"] == "manual")

    def test_rename_updates_titles_and_rejects_bad_ones(self):
        first = self.manual_session()
        overview = self.api("sessions/rename", id=first, title="  手动核对记录  ")
        self.assertEqual(next(item["title"] for item in overview["sessions"] if item["id"] == first), "手动核对记录")
        # Renaming again keeps the newest name across a fresh load.
        self.api("sessions/rename", id=first, title="第二次命名")
        self.assertEqual(next(item["title"] for item in self.api("workspaces")["sessions"] if item["id"] == first),
                         "第二次命名")
        for bad in ("", "   ", "x" * 121, 5, None):
            with self.subTest(bad=bad):
                self.assertRaises(RequestError, self.api, "sessions/rename", id=first, title=bad)
        self.assertRaises(RequestError, self.api, "sessions/rename", id="s-nonexistent", title="x")

    def test_delete_removes_archived_sessions_but_never_the_live_one(self):
        first = self.manual_session()
        second = self.manual_session()
        overview = self.api("sessions/delete", id=first)
        self.assertNotIn(first, [item["id"] for item in overview["sessions"]])
        self.assertIn(second, [item["id"] for item in overview["sessions"]])
        self.assertRaises(RequestError, self.api, "sessions/delete", id=first)
        # A live bridged journal refuses deletion.
        key = self.api("bridge/start", kind="web")["id"]
        live = self.desk.journal.id
        self.assertRaisesRegex(RequestError, "当前会话", self.api, "sessions/delete", id=live)
        self.assertIn(live, [item["id"] for item in self.api("workspaces")["sessions"]])

    def test_history_pages_from_the_newest_window(self):
        first = self.manual_session()
        full = self.api("sessions/history", id=first)
        newest = self.api("sessions/history", id=first, before=0)
        self.assertEqual(newest["total"], len(full["messages"]))
        self.assertEqual(len(newest["messages"]), min(80, newest["total"]))
        self.assertEqual(newest["messages"], full["messages"][-len(newest["messages"]):])
        if newest["next_before"] is None:
            return
        older = self.api("sessions/history", id=first, before=newest["next_before"])
        self.assertEqual(older["messages"], full["messages"][:newest["next_before"]])
        self.assertIsNone(older["next_before"])
        self.assertRaises(RequestError, self.api, "sessions/history", id=first, before=-1)

    def test_workspace_path_completion_lists_directories_only(self):
        base = str(self.base)
        listed = self.api("workspace/complete", prefix=base + "/")["completions"]
        names = [Path(item).name for item in listed]
        for expected in ("project", "gone", "state"):
            self.assertIn(expected, names)
        self.assertTrue(all(item.endswith(os.sep) and item.startswith(base) for item in listed))
        (self.base / "plain.txt").write_text("x", encoding="utf-8")
        self.assertNotIn("plain.txt", [Path(item).name for item in
                                       self.api("workspace/complete", prefix=base + "/")["completions"]])
        partial = self.api("workspace/complete", prefix=base + "/pro")["completions"]
        self.assertEqual([Path(item).name for item in partial], ["project"])
        hidden = self.api("workspace/complete", prefix=base + "/")["completions"]
        (self.base / ".secret-dir").mkdir()
        self.assertNotIn(".secret-dir", [Path(item).name for item in hidden])
        self.assertIn(".secret-dir", [Path(item).name for item in
                                      self.api("workspace/complete", prefix=base + "/.")["completions"]])
        self.assertEqual(self.api("workspace/complete", prefix="relative/path")["completions"], [])
        self.assertEqual(self.api("workspace/complete", prefix=base + "/missing-")["completions"], [])


if __name__ == "__main__":
    unittest.main()
