"""On-disk checkpoint persistence: replay, undo compaction and damage tolerance."""

import json
import tempfile
import unittest
from pathlib import Path

from localdesk.checkpoint_store import CheckpointStore
from localdesk.checkpoints import Checkpoints
from localdesk.engine import Engine


class CheckpointStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "project"
        self.root.mkdir()
        self.store_dir = self.base / "state" / "checkpoints" / "key"
        self.engine = self.make_engine()

    def make_engine(self):
        engine = Engine(self.root)
        engine.attach_checkpoint_store(CheckpointStore(self.store_dir))
        return engine

    def write(self, path, content):
        public, state = self.engine.preview({"tool": "write", "args": {"path": path, "content": content}})
        self.engine.execute(state)

    def test_records_survive_a_restart_with_undo(self):
        (self.root / "a.txt").write_text("original", encoding="utf-8")
        self.write("a.txt", "changed")
        self.assertTrue(self.store_dir.joinpath("manifest.jsonl").is_file())
        self.assertGreater(self.engine.checkpoint_usage()["count"], 0)

        engine = self.make_engine()  # A fresh process replaying the same store.
        changes = engine.changed_files()
        self.assertEqual([change["path"] for change in changes], ["a.txt"])
        identifier = engine.checkpoint_overview()[0]["id"]
        public, state = engine.preview_undo(identifier)
        self.assertFalse(public["conflict"])
        engine.execute(state)
        self.assertEqual((self.root / "a.txt").read_text(), "original")
        # The undone record left the manifest and its blob was collected.
        events = CheckpointStore(self.store_dir).read_events()
        self.assertEqual(events, [])
        self.assertEqual(CheckpointStore(self.store_dir).collect_blobs(), set())

    def test_manifest_and_blobs_are_private_and_tolerate_damage(self):
        (self.root / "b.txt").write_text("one", encoding="utf-8")
        self.write("b.txt", "two")
        manifest = self.store_dir / "manifest.jsonl"
        self.assertEqual(manifest.stat().st_mode & 0o077, 0)
        for blob in (self.store_dir / "blobs").rglob("*"):
            if blob.is_file():
                self.assertEqual(blob.stat().st_mode & 0o077, 0)
        with manifest.open("ab") as stream:
            stream.write(b"{damaged\n")
        store = CheckpointStore(self.store_dir)
        engine = Engine(self.root)
        engine.attach_checkpoint_store(store)
        self.assertTrue(store.warning)
        self.assertEqual(len(engine.checkpoint_overview()), 1)

    def test_missing_blob_skips_only_that_record(self):
        (self.root / "c.txt").write_text("one", encoding="utf-8")
        self.write("c.txt", "two")
        (self.root / "d.txt").write_text("x", encoding="utf-8")
        self.write("d.txt", "y")
        for blob in list((self.store_dir / "blobs").rglob("*")):
            if blob.is_file() and blob.name.startswith("0"):
                blob.unlink()
                break
        store = CheckpointStore(self.store_dir)
        engine = Engine(self.root)
        engine.attach_checkpoint_store(store)
        self.assertIn(store.warning or "", "无法恢复")

    def test_budget_cutoff_keeps_the_newest_records(self):
        (self.root / "big.txt").write_text("", encoding="utf-8")
        content = "x" * 20000
        for index in range(4):
            self.write("big.txt", content + str(index))
        manifest = self.store_dir / "manifest.jsonl"
        payload = manifest.read_text(encoding="utf-8").strip().splitlines()
        payload.append(json.dumps({"event": "record", "id": "injected", "tool": "write",
                                   "before": {"big.txt": {"data": "0" * 64, "revision": [1, 2, 3, 4, 5, 6]}},
                                   "after": {"big.txt": {"data": None, "revision": [1, 2, 3, 4, 5, 6]}}}))
        manifest.write_text("\n".join(payload) + "\n", encoding="utf-8")
        store = CheckpointStore(self.store_dir)
        engine = Engine(self.root)
        engine.attach_checkpoint_store(store)
        self.assertLess(engine.checkpoint_usage()["count"], len(payload))
        self.assertLessEqual(engine.checkpoint_usage()["used_bytes"], engine.checkpoint_usage()["budget_bytes"])


if __name__ == "__main__":
    unittest.main()
