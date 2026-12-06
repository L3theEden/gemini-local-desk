import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from localdesk import chat, engine, process_exec


class EngineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.root.mkdir()
        self.tools = engine.Engine(self.root, {})

    def preview(self, tool, **args):
        return self.tools.preview({"tool": tool, "args": args})

    def execute(self, tool, **args):
        return self.tools.execute(self.preview(tool, **args)[1])

    def test_create_inspect_read_edit(self):
        (self.root / "docs").mkdir()
        path = "docs/文档.md"
        preview, create = self.preview("write", path=path, content="你好\nline 2\n")
        self.assertIn("+你好", preview["detail"])
        self.assertFalse((self.root / path).exists())
        self.tools.execute(create)
        self.assertEqual(self.execute("list")["entries"], [{"name": "docs", "type": "dir"}])
        self.assertEqual(self.execute("read", path=path, start=2, limit=1)["text"], "line 2\n")
        if os.name == "posix":
            (self.root / path).chmod(0o754)
        preview, edit = self.preview("write", path=path, content="updated")
        self.assertIn("-你好", preview["detail"])
        self.assertIn("+updated", preview["detail"])
        self.tools.execute(edit)
        self.assertEqual((self.root / path).read_text(), "updated")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE((self.root / path).stat().st_mode), 0o754)
        self.assertEqual(list((self.root / "docs").glob(".localdesk-*")), [])

    def test_does_not_clobber_user_changes(self):
        new = self.preview("write", path="test.txt", content="new")[1]
        target = self.root / "test.txt"
        target.write_text("user edit")
        with self.assertRaises(ValueError):
            self.tools.execute(new)
        old = self.preview("write", path="test.txt", content="overwrite")[1]
        read = self.preview("read", path="test.txt")[1]
        target.write_text("another user edit")
        for op in [old, read]:
            with self.assertRaises(ValueError):
                self.tools.execute(op)
        self.assertEqual(target.read_text(), "another user edit")

    def test_nested_write_preview_is_side_effect_free_and_publishes_complete_files(self):
        existing = self.root / "docs"
        existing.mkdir()
        (existing / "notes.md").write_bytes(b"separate namesake")
        for folder, content in [("drafts", "版本一\n"), ("empty", "")]:
            path = f"docs/{folder}/inner/notes.md"
            preview, plan = self.preview("write", path=path, content=content)
            self.assertIn(f"docs/{folder}/inner", preview["detail"])
            self.assertIn("+版本一" if content else "空文件", preview["detail"])
            self.assertFalse((existing / folder).exists())
            expected = content.encode("utf-8")
            real_link = os.link

            def publish(src, dst, **kwargs):
                self.assertFalse((self.root / path).exists())
                temp = (self.root / path).parent / Path(src).name
                self.assertEqual(temp.read_bytes(), expected)
                return real_link(src, dst, **kwargs)

            with patch.object(os, "link", side_effect=publish):
                result = self.tools.execute(plan)
            self.assertEqual((result["path"], result["bytes_written"]), (path, len(expected)))
            self.assertEqual(self.tools.checkpoint_overview()[-1]["id"], result["checkpoint_id"])
            self.assertEqual((self.root / path).read_bytes(), expected)
        self.assertEqual((existing / "notes.md").read_bytes(), b"separate namesake")
        self.assertEqual(list(existing.rglob(".localdesk-*")), [])

    def test_nested_write_rejects_changed_anchor_and_preexisting_directory(self):
        base = self.root / "existing"
        base.mkdir()
        _, plan = self.preview("write", path="existing/new/child/leaf", content="approved")
        base.rename(self.root / "original")
        base.mkdir()
        with self.assertRaisesRegex(ValueError, "父目录"):
            self.tools.execute(plan)
        self.assertEqual(list(base.iterdir()), [])
        _, plan = self.preview("write", path="existing/new/child/leaf", content="approved")
        (base / "new").mkdir()
        marker = base / "new/keep"
        marker.write_bytes(b"user file")
        with self.assertRaisesRegex(ValueError, "重新预览"):
            self.tools.execute(plan)
        self.assertEqual(marker.read_bytes(), b"user file")
        self.assertFalse((base / "new/child").exists())
        (base / "new/child").write_bytes(b"occupied by a file")
        with self.assertRaises((OSError, ValueError)):
            self.preview("write", path="existing/new/child/leaf", content="approved")
        self.assertEqual((base / "new/child").read_bytes(), b"occupied by a file")

    def test_nested_write_rolls_back_only_its_new_directories_on_failure(self):
        base = self.root / "existing"
        base.mkdir()
        _, plan = self.preview("write", path="existing/new/child/leaf", content="approved")
        real_mkdir = os.mkdir

        def fail_second(path, *args, **kwargs):
            if Path(path).name == "child":
                raise OSError("cannot make child")
            return real_mkdir(path, *args, **kwargs)

        with patch.object(os, "mkdir", side_effect=fail_second), self.assertRaisesRegex(OSError, "make child"):
            self.tools.execute(plan)
        self.assertEqual(list(base.iterdir()), [])
        with patch.object(os, "fsync", side_effect=OSError("disk full")), self.assertRaisesRegex(OSError, "disk full"):
            self.tools.execute(plan)
        self.assertEqual(list(base.iterdir()), [])
        with patch.object(os, "fsync", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.tools.execute(plan)
        self.assertEqual(list(base.iterdir()), [])
        self.assertEqual(self.tools.execute(plan)["bytes_written"], 8)

    def test_nested_write_does_not_overwrite_file_created_immediately_before_publication(self):
        path = "new/child/leaf"
        _, plan = self.preview("write", path=path, content="approved")
        real_link = os.link

        def arrive(*args, **kwargs):
            (self.root / path).write_bytes(b"another writer")
            return real_link(*args, **kwargs)

        with patch.object(os, "link", side_effect=arrive), self.assertRaisesRegex(ValueError, "目标文件已存在"):
            self.tools.execute(plan)
        self.assertEqual((self.root / path).read_bytes(), b"another writer")
        self.assertEqual(list(self.root.rglob(".localdesk-*")), [])

    @unittest.skipUnless(os.name == "posix", "rename an open directory during a write")
    def test_nested_write_detects_rename_during_flush_and_preserves_replacement(self):
        base = self.root / "new"
        moved = self.root / "relocated"
        _, plan = self.preview("write", path="new/child/leaf", content="approved")
        real_fsync = os.fsync

        def relocate(fd):
            real_fsync(fd)
            base.rename(moved)
            (base / "child").mkdir(parents=True)

        with patch.object(os, "fsync", side_effect=relocate), self.assertRaisesRegex(ValueError, "父目录"):
            self.tools.execute(plan)
        self.assertEqual(list((base / "child").iterdir()), [])
        self.assertTrue(moved.is_dir())
        self.assertFalse(any(self.root.rglob("leaf")))
        self.assertFalse(any(self.root.rglob(".localdesk-*")))

    def test_mkdir_creates_only_the_previewed_directory(self):
        preview, plan = self.preview("mkdir", path="source")
        self.assertIn("source", preview["title"])
        self.assertFalse((self.root / "source").exists())
        self.assertEqual(self.tools.execute(plan), {"path": "source", "created": True})
        self.assertTrue(self.execute("mkdir", path="source/组件")["created"])
        with self.assertRaises(ValueError):
            self.preview("mkdir", path="source")
        for path in ("../outside", ".", ".private", "missing/child"):
            with self.assertRaises((ValueError, OSError)):
                self.preview("mkdir", path=path)
        _, pending = self.preview("mkdir", path="source/leaf")
        (self.root / "source").rename(self.root / "previous")
        (self.root / "source").mkdir()
        with self.assertRaisesRegex(ValueError, "父目录"):
            self.tools.execute(pending)
        self.assertFalse((self.root / "source" / "leaf").exists())
        _, race = self.preview("mkdir", path="occupied")
        (self.root / "occupied").write_bytes(b"kept")
        with self.assertRaises(FileExistsError):
            self.tools.execute(race)
        self.assertEqual((self.root / "occupied").read_bytes(), b"kept")

    def test_overlapping_writes_consume_same_base_once(self):
        (self.root / "draft.txt").write_text("old")
        plans = [self.preview("write", path="draft.txt", content=str(i))[1] for i in range(2)]
        barrier = threading.Barrier(2)
        finished = []

        def run(plan):
            barrier.wait()
            try:
                self.tools.execute(plan)
            except ValueError:
                return
            finished.append(plan.content)

        workers = [threading.Thread(target=run, args=(p,)) for p in plans]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        self.assertEqual(finished, [(self.root / "draft.txt").read_text()])

    def test_paths_and_private_entries(self):
        for path in ("../neighbor", "/abs", "ok/../neighbor", r"C:\other", "a:b",
                     "CON.txt", ".git/config", "dir/.env", "ca.PEM", "x\x00y"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.preview("write", path=path, content="data")
        for name in (".env", "credentials.json", "token.key", "ok.md"):
            (self.root / name).touch()
        self.assertEqual(self.execute("list")["entries"], [{"name": "ok.md", "type": "file"}])
        # Common engineering dotfiles/dotdirs are editable while secret names stay blocked everywhere.
        self.execute("write", path=".github/workflows/ci.yml", content="name: CI\n")
        self.execute("write", path=".gitignore", content="coverage/\n")
        self.execute("write", path=".vscode/settings.json", content='{"editor.tabSize": 2}\n')
        self.execute("write", path=".vscode/tasks.json", content='{"version": "2.0.0"}\n')
        (self.root / ".vscode" / "launch.json").write_text('{"env":{"SECRET":"1"}}', encoding="utf-8")
        self.assertEqual(self.execute("read", path=".github/workflows/ci.yml")["text"], "name: CI\n")
        self.assertEqual(self.execute("read", path=".vscode/settings.json")["text"], '{"editor.tabSize": 2}\n')
        self.assertEqual([e["name"] for e in self.execute("list", path=".vscode")["entries"]],
                         ["settings.json", "tasks.json"])
        for blocked in (".github/.env", ".vscode/secrets.json", ".vscode/launch.json", ".vscode/sftp.json",
                        ".ssh/config", ".git/HEAD"):
            with self.subTest(blocked=blocked), self.assertRaises(ValueError):
                self.preview("write", path=blocked, content="nope")

    def test_page_byte_budget_resumes_at_complete_line(self):
        text = "abcde\n" * 4
        (self.root / "page").write_bytes(text.encode("utf-8"))
        with patch.object(engine, "MAX_READ", 10):
            first = self.execute("read", path="page")
            self.assertEqual(first["text"], "abcde\n")
            self.assertEqual(first["next_start"], 2)
            self.assertFalse(first["line_truncated"])
        with patch.object(engine, "MAX_READ", 3):
            self.assertTrue(self.execute("read", path="page")["line_truncated"])

    @unittest.skipUnless(os.name == "posix", "symlink/mkfifo permissions")
    def test_symlink_and_special_files(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        original = outside / "original.txt"
        original.write_text("private")
        (self.root / "linked").symlink_to(outside, target_is_directory=True)
        (self.root / "filelink").symlink_to(original)
        os.link(original, self.root / "hardlink")
        os.mkfifo(self.root / "pipe")
        for path in ["linked/original.txt", "linked/absent/deeper/target", "filelink", "hardlink", "pipe"]:
            for op, extra in [("read", {}), ("write", {"content": "data"})]:
                with self.subTest(path=path), self.assertRaises((OSError, ValueError)):
                    self.preview(op, path=path, **extra)
        self.assertEqual(self.execute("list")["entries"], [])
        self.assertFalse((outside / "absent").exists())

    def test_invalid_size_binary_and_arguments(self):
        for data in [b"hello\0", b"\xff", b"x" * (engine.MAX_RANGE_FILE + 1)]:
            (self.root / "invalid").write_bytes(data)
            with self.assertRaises(ValueError):
                self.execute("read", path="invalid")
            with self.assertRaises(ValueError):
                self.preview("write", path="invalid", content="cannot overwrite")
        for request in [{"tool": {}, "args": {}}, {"tool": "list", "args": [], "extra": 1},
                        {"tool": "run", "args": {"argv": ["ls"]}},
                        {"tool": "read", "args": {"path": "ok", "limit": True}}]:
            with self.assertRaises(ValueError):
                self.tools.preview(request)

    def test_only_configured_argv_runs_in_workspace(self):
        script = "import pathlib,sys;print(pathlib.Path.cwd().name,sys.argv[1]); sys.exit(7)"
        self.tools = engine.Engine(self.root, {"check": [sys.executable, "-c", script, "a ; b"]})
        for args in [{"task": "missing"}, {"task": "check", "args": ["untrusted"]}]:
            with self.assertRaises(ValueError):
                self.preview("run", **args)
        preview, approved = self.preview("run", task="check")
        self.assertIn('"a ; b"', preview["detail"])
        result = self.tools.execute(approved)
        self.assertEqual(result["output"].strip(), "project a ; b")
        self.assertEqual(result["exit_code"], 7)
        self.assertFalse(result["timed_out"])

    def test_named_command_lookup_skips_workspace_and_relative_path(self):
        program = "check-tool.exe" if os.name == "nt" else "check-tool"
        (self.root / program).touch(mode=0o755)
        installed = self.root.parent / "installed"
        installed.mkdir()
        (installed / program).touch(mode=0o755)
        self.tools = engine.Engine(self.root, {"check": ["check-tool"]})
        with patch.dict(os.environ, {"PATH": os.pathsep.join([".", str(self.root), str(installed)])}):
            preview, _ = self.preview("run", task="check")
            self.assertEqual(Path(json.loads(preview["detail"])[0]), installed / program)
        with patch.dict(os.environ, {"PATH": os.pathsep.join([".", str(self.root)])}):
            with self.assertRaises(ValueError):
                self.preview("run", task="check")
        self.tools = engine.Engine(self.root, {"check": ["./" + program]})
        preview, _ = self.preview("run", task="check")
        self.assertTrue(Path(json.loads(preview["detail"])[0]).samefile(self.root / program))

    def test_read_only_files_stay_read_only(self):
        path = self.root / "read-only.txt"
        path.write_text("original")
        path.chmod(0o444)
        try:
            with self.assertRaises(ValueError):
                self.preview("write", path=path.name, content="new")
            self.assertEqual(path.read_text(), "original")
        finally:
            path.chmod(0o644)

    @unittest.skipUnless(os.name == "posix", "POSIX process group cleanup")
    def test_child_holding_pipe_does_not_outlive_task(self):
        marker = self.root / "marker"
        child = "import pathlib,time; time.sleep(0.5); pathlib.Path('marker').touch()"
        parent = ("import pathlib,subprocess,sys; sys.stdout.buffer.write(b'x' * 100000); sys.stdout.flush(); "
                  "subprocess.Popen([sys.executable,'-c',sys.argv[1]]); pathlib.Path('child-started').touch()")
        self.tools = engine.Engine(self.root, {"check": [sys.executable, "-c", parent, child]})
        result = self.execute("run", task="check")
        self.assertEqual(result["exit_code"], 0)
        self.assertTrue((self.root / "child-started").exists())
        self.assertTrue(result["output_truncated"])
        time.sleep(0.6)
        self.assertFalse(marker.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX process group cleanup")
    def test_exiting_process_group_rechecks_permission_error(self):
        proc = Mock(pid=12345)
        with patch.object(os, "killpg", side_effect=[PermissionError(), ProcessLookupError()]) as kill:
            self.assertIsNone(process_exec.kill_task(proc))
        self.assertEqual(kill.call_count, 2)
        proc.wait.assert_called_once()
        proc.kill.assert_not_called()

        proc.wait.side_effect = subprocess.TimeoutExpired("test", 0.1)
        proc.poll.return_value = None
        with patch.object(os, "killpg", side_effect=PermissionError()):
            self.assertIn("12345", process_exec.kill_task(proc))
        proc.kill.assert_called_once()

    def test_task_timeout_and_large_output_preserve_completion_and_history_tail(self):
        program = ("import pathlib,sys; sys.stdout.buffer.write(b'x' * 100000); sys.stdout.flush(); "
                   "pathlib.Path('finished').touch(); sys.stderr.buffer.write(b'final diagnostic\\n'); sys.exit(13)")
        self.tools = engine.Engine(self.root, {
            "busy": [sys.executable, "-c", "import sys,time; sys.stdout.buffer.write(b'x' * 100000); time.sleep(20)"],
            "large": [sys.executable, "-c", program],
        })
        with patch.object(process_exec, "TASK_TIMEOUT", 0.4):
            self.assertTrue(self.execute("run", task="busy")["timed_out"])
        result = {"tool": "run", **self.execute("run", task="large")}
        self.assertTrue((self.root / "finished").exists())
        self.assertEqual(result["exit_code"], 13)
        self.assertFalse(result["timed_out"])
        self.assertTrue(result["output_truncated"])
        self.assertEqual(len(result["output"].encode()), engine.MAX_OUTPUT)
        self.assertTrue(result["output"].endswith("final diagnostic\n"))
        history = chat.Chat()
        row = history.begin_tool("run")
        history.finish_tool(row, "error", "large", result, json.dumps({"result": result}))
        self.assertTrue(row["result_truncated"])
        self.assertLessEqual(len(row["result"].encode()), chat.MAX_TOOL_RESULT)
        preview = json.loads(row["result"])["result"]
        self.assertEqual(preview["exit_code"], 13)
        self.assertTrue(result["output"].endswith(preview["output"]))
        self.assertTrue(preview["output"].endswith("final diagnostic\n"))

    def test_reader_rechecks_when_child_exits_between_read_and_poll(self):
        proc = Mock()
        proc.stdout = io.BytesIO()
        proc.returncode = proc.poll.return_value = 13
        # read would block immediately before the process's final write and exit.
        read = Mock(side_effect=[None, b"last write\n", b""])
        with patch.object(subprocess, "Popen", return_value=proc), patch.object(process_exec, "windows_job", return_value=None), \
                patch.object(process_exec, "kill_task") as cleanup, patch.object(process_exec, "pipe_reader", return_value=read):
            result = process_exec.run_process(["unused"], self.root)
        self.assertEqual(result["output"], "last write\n")
        self.assertFalse(result["output_truncated"])
        cleanup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
