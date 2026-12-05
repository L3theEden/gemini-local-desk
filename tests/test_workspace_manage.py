"""Session, workspace-record and manual-batch journaling management."""

import json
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


if __name__ == "__main__":
    unittest.main()
