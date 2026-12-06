import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localdesk.chat import Chat
from localdesk.workspaces import WorkspaceStore
from localdesk import workspaces


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "project"
        self.root.mkdir()
        self.data = self.base / "private"
        self.store = WorkspaceStore(self.root, self.data)

    def test_restarted_transcript_preserves_messages_and_final_tool_status_without_tickets(self):
        journal = self.store.begin_session("web")
        chat = Chat()
        chat.bind_journal(journal)
        chat.start("总结项目")
        row = chat.begin_tool("command")
        chat.tool(row, "pending", preview_id="secret-approval")
        result = {"tool": "command", "cwd": ".", "exit_code": 7, "timed_out": False, "output": "x" * 16000}
        chat.finish_tool(row, "executed", "运行测试", result, json.dumps({"result": result}))
        other = self.store.begin_session("web", parent_id=journal.id)
        other.archive()
        restarted = WorkspaceStore(self.root, self.data)
        loaded = restarted.history(journal.id)
        self.assertTrue(loaded["read_only"])
        self.assertFalse(loaded["can_send"])
        self.assertIsNone(loaded["bridge"])
        command = loaded["messages"][-1]
        self.assertEqual(json.loads(command["result"])["result"]["exit_code"], 7)
        self.assertLessEqual(len(command["result"].encode()), 4096)
        self.assertNotIn("secret-approval", journal.path.read_text(encoding="utf-8"))
        self.assertNotIn("preview_id", command)
        self.assertEqual(restarted.history(other.id)["session"]["parent_id"], journal.id)

    def test_private_permissions_and_recent_ten_projects(self):
        for index in range(12):
            root = self.base / f"project{index}"
            root.mkdir()
            self.store.open_workspace(root, "all")
        overview = self.store.overview()
        self.assertEqual(len(overview["workspaces"]), 10)
        self.assertTrue(overview["workspaces"][0]["current"])
        meta = json.loads((self.store.workspace_dir / "meta.json").read_text(encoding="utf-8"))
        self.assertNotIn("git_write", meta)
        if os.name == "posix":
            for directory in (self.data, self.data / "workspaces", self.store.workspace_dir, self.store.sessions_dir):
                self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual((self.data / "recent.json").stat().st_mode & 0o777, 0o600)

    def test_corrupt_lines_are_skipped_and_pending_is_display_only(self):
        journal = self.store.begin_session("web")
        journal.record({"id": "m1", "role": "tool", "text": "read", "state": "pending", "preview_id": "bad"})
        with journal.path.open("ab") as stream:
            stream.write(b"not json\n{\"event\":\"message\",\"row\":null}\n")
        journal.record({"id": "m2", "role": "assistant", "text": "完成"})
        loaded = self.store.history(journal.id)
        self.assertEqual([row["id"] for row in loaded["messages"]], ["m1", "m2"])
        self.assertEqual(loaded["messages"][0]["state"], "interrupted")
        self.assertTrue(loaded["warning"])

    @unittest.skipIf(os.name == "nt", "symlink creation requires elevation on Windows")
    def test_symlink_and_wrong_owner_storage_are_nonfatal(self):
        journal = self.store.begin_session("web")
        target = self.base / "outside"
        target.write_text("untouched", encoding="utf-8")
        journal.path.unlink()
        journal.path.symlink_to(target)
        journal.record({"id": "m1", "role": "user", "text": "secret"})
        self.assertEqual(target.read_text(encoding="utf-8"), "untouched")
        self.assertEqual(self.store.overview()["sessions"], [])
        self.assertTrue(self.store.warning)
        real_uid = os.getuid()
        with patch.object(workspaces.os, "getuid", return_value=real_uid + 1):
            other = WorkspaceStore(self.root, self.data)
            self.assertTrue(other.warning)
            self.assertEqual(other.overview()["sessions"], [])

    def test_append_cap_and_oldest_archived_eviction(self):
        with patch.object(workspaces, "MAX_SESSION_BYTES", 1200):
            journal = self.store.begin_session("web")
            for index in range(10):
                journal.record({"id": f"m{index}", "role": "assistant", "text": "a" * 300})
            self.assertLessEqual(journal.path.stat().st_size, 1200)
            self.assertTrue(journal.exhausted)
            self.assertTrue(self.store.history(journal.id)["truncated"])
        journal.archive()
        first = journal.id
        for _ in range(24):
            item = self.store.begin_session("web")
            item.archive()
        sessions = self.store.overview()["sessions"]
        self.assertEqual(len(sessions), 20)
        self.assertNotIn(first, [item["id"] for item in sessions])

    def test_linked_session_directory_cannot_write_outside_private_store(self):
        if os.name == "nt":
            self.skipTest("symlinks require elevation on Windows")
        outside = self.base / "outside-dir"
        outside.mkdir()
        self.store.sessions_dir.rmdir()
        self.store.sessions_dir.symlink_to(outside, target_is_directory=True)
        journal = self.store.begin_session("web")
        journal.record({"id": "m1", "role": "user", "text": "secret"})
        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue(self.store.warning)

    def test_existing_mode_restores_without_git_grants_and_invalid_mode_defaults_to_read(self):
        for mode in ("ask", "write", "all"):
            self.store.open_workspace(self.root, mode)
            restarted = WorkspaceStore(self.root, self.data)
            self.assertEqual(restarted.mode, mode)
            self.assertNotIn("git", (self.store.workspace_dir / "meta.json").read_text(encoding="utf-8"))
        meta = self.store.workspace_dir / "meta.json"
        meta.write_text(json.dumps({"path": str(self.root), "mode": {"bad": "shape"}}), encoding="utf-8")
        self.assertEqual(WorkspaceStore(self.root, self.data).mode, "read")

    def test_twentieth_active_session_is_limit_and_abandoned_sessions_can_be_evicted(self):
        for _ in range(20):
            self.store.begin_session("web")
        with self.assertRaises(ValueError):
            self.store.begin_session("web")
        self.assertEqual(len(list(self.store.sessions_dir.glob("*.jsonl"))), 20)
        restarted = WorkspaceStore(self.root, self.data)
        restarted.begin_session("web")
        self.assertEqual(len(list(self.store.sessions_dir.glob("*.jsonl"))), 20)

    def test_history_strips_executable_controls_even_from_manually_modified_rows(self):
        journal = self.store.begin_session("web")
        journal.record({"id": "m1", "role": "tool", "text": "write", "tool": "write", "state": "executed",
                        "preview_id": "approval", "checkpoint_id": "undo-token",
                        "result": json.dumps({"result": {"tool": "write", "path": "a.py", "checkpoint_id": "undo-token"}})})
        restored = self.store.history(journal.id)
        self.assertNotIn("undo-token", json.dumps(restored))
        self.assertNotIn("approval", json.dumps(restored))
        self.assertFalse(restored["messages"][0]["result_truncated"])

    def test_long_batch_paths_survive_tool_preview_compaction(self):
        paths = [f"dir{index}/" + "x" * 900 + ".py" for index in range(8)]
        result = {"tool": "read", "files": [{"path": path, "text": "a" * 8000} for path in paths]}
        row = workspaces.stored_row({"id": "m1", "role": "tool", "text": "read",
                                    "result": json.dumps({"result": result})})
        retained = json.loads(row["result"])["result"]["files"]
        self.assertEqual([item["path"] for item in retained], paths)
        self.assertLessEqual(sum(len(item.get("text", "").encode()) for item in retained), 4096)

    def test_deeply_corrupt_lines_and_nonfinite_timestamps_do_not_crash_history(self):
        journal = self.store.begin_session("web")
        with journal.path.open("ab") as stream:
            stream.write(("[" * 1500 + "0" + "]" * 1500 + "\n").encode())
            stream.write(b'{"event":"archived","updated_at":1e308}\n')
            stream.write(b'{"event":"message","row":{"id":"damaged","role":"assistant","text":"\\ud800"}}\n')
        journal.record({"id": "m1", "role": "user", "text": "valid"})
        loaded = self.store.history(journal.id)
        self.assertEqual(loaded["messages"][-1]["text"], "valid")
        json.dumps(loaded, ensure_ascii=False).encode("utf-8")
        self.assertLess(loaded["session"]["updated_at"], 253402300799)
        self.assertTrue(loaded["warning"])

    def test_session_list_reuses_only_unchanged_private_file_metadata(self):
        journal = self.store.begin_session("web")
        journal.record({"id": "m1", "role": "user", "text": "first"})
        self.store.overview()
        with patch.object(self.store, "_load", wraps=self.store._load) as read:
            self.assertEqual(self.store.overview()["sessions"][0]["title"], "first")
            self.assertEqual(read.call_count, 0)
            journal.record({"id": "m1", "role": "user", "text": "changed"})
            self.assertEqual(self.store.overview()["sessions"][0]["title"], "changed")
            self.assertEqual(read.call_count, 1)
            if os.name == "posix":
                journal.path.chmod(0o644)
                self.assertEqual(self.store.overview()["sessions"], [])
                self.assertTrue(self.store.warning)

    def test_reference_wire_text_does_not_replace_visible_user_message(self):
        from localdesk.relay import Bridge
        bridge = Bridge("web")
        bridge.chat.handshake = False
        bridge.chat.send(bridge, "q1", "用户原文", wire_text="本机资料\n用户原文")
        self.assertEqual(bridge.chat.messages[-1]["text"], "用户原文")
        self.assertEqual(bridge.chat.outbound["text"], "本机资料\n用户原文")
        self.assertEqual(bridge.chat.send(bridge, "q1", "用户原文", wire_text="ignored-retry"), {"ok": True, "id": "q1"})

    def test_prune_skips_live_other_process_session_and_clears_cache_on_switch(self):
        live = self.store.begin_session("web")
        archived = []
        for _ in range(19):
            item = self.store.begin_session("web")
            item.archive()
            archived.append(item.id)
        second = WorkspaceStore(self.root, self.data)
        with patch.object(WorkspaceStore, "_other_process_alive", side_effect=lambda pid: pid == os.getpid()):
            second.begin_session("web")
        ids = {item["id"] for item in second.overview()["sessions"]}
        self.assertIn(live.id, ids)
        self.assertNotIn(archived[0], ids)
        other_root = self.base / "other-project"
        other_root.mkdir()
        self.assertTrue(second._meta_cache)
        second.open_workspace(other_root)
        self.assertEqual(second._meta_cache, {})

    def test_state_transitions_write_compact_patch_events_and_replay_identically(self):
        journal = self.store.begin_session("web")
        large_detail = "line\n" * 600
        large_result = json.dumps({"result": {"tool": "command", "exit_code": 0, "output": "ok\n" * 800}})
        row = {"id": "t1", "role": "tool", "tool": "command", "text": "运行命令", "state": "pending", "detail": large_detail}
        journal.record(row)
        row["state"] = "running"
        journal.record(row)
        row["state"] = "executed"
        row["result"] = large_result
        journal.record(row)
        row["delivery"] = "delivered"
        journal.record(row)
        journal.record(row)  # Exact no-op duplicate should not append another line.
        raw_lines = [json.loads(line) for line in journal.path.read_text(encoding="utf-8").splitlines()]
        events = [entry["event"] for entry in raw_lines]
        self.assertEqual(events, ["session", "message", "patch", "patch", "patch"])
        # The delivery patch must not duplicate detail or result.
        self.assertEqual(raw_lines[-1]["set"], {"delivery": "delivered"})
        loaded = self.store.history(journal.id)["messages"]
        self.assertEqual(len(loaded), 1)
        self.assertEqual((loaded[0]["state"], loaded[0]["delivery"]), ("executed", "delivered"))
        self.assertEqual(json.loads(loaded[0]["result"])["result"]["exit_code"], 0)
        # Removing an optional field emits an unset patch and replays cleanly.
        row.pop("delivery", None)
        journal.record(row)
        self.assertNotIn("delivery", self.store.history(journal.id)["messages"][0])

    def test_failed_append_does_not_poison_patch_state_and_exhausted_session_still_archives(self):
        journal = self.store.begin_session("web")
        row = {"id": "t1", "role": "tool", "tool": "command", "text": "测试", "state": "pending"}
        with patch.object(journal, "_append", return_value=False):
            journal.record(row)
        self.assertNotIn("t1", journal._written)
        row["state"] = "executed"
        journal.record(row)
        loaded = self.store.history(journal.id)["messages"]
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0]["state"], "executed")
        # Reaching the 2 MiB budget still allows archiving into _ARCHIVE_RESERVE.
        with patch.object(workspaces, "MAX_SESSION_BYTES", 1200):
            capped = self.store.begin_session("web")
            for idx in range(10):
                capped.record({"id": f"m{idx}", "role": "assistant", "text": "x" * 280})
            self.assertTrue(capped.exhausted)
            capped.archive()
            meta, _ = self.store._load(capped.id)
            self.assertTrue(meta["explicit_archived"])
        # Compacted command summary preserves duration_ms.
        big = {"result": {"tool": "command", "exit_code": 0, "duration_ms": 432, "output": "z" * 16000}}
        summary = workspaces._summary_result(json.dumps(big))
        self.assertEqual(json.loads(summary)["result"]["duration_ms"], 432)


if __name__ == "__main__":
    unittest.main()
