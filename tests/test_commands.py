import json
import os
import shlex
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from localdesk import chat, engine


class CommandTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.engine = engine.Engine(self.root, {})

    def preview(self, command, **args):
        return self.engine.preview({"tool": "command", "args": {"command": command, **args}})

    def script(self, source):
        name = "command with spaces.py"
        (self.root / name).write_text(source, encoding="utf-8")
        if os.name == "nt":
            return f'"{sys.executable}" "{name}"'
        return shlex.join([sys.executable, name])

    def cancel_after_marker(self, plan, name):
        marker = self.root / name
        cancel = threading.Event()
        result = {}
        thread = threading.Thread(target=lambda: result.update(self.engine.execute(plan, cancel_event=cancel)))
        thread.start()
        deadline = time.monotonic() + 5
        try:
            while not marker.exists() and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(marker.exists())
        finally:
            cancel.set()
            thread.join(timeout=6)
        self.assertFalse(thread.is_alive())
        self.assertTrue(result["cancelled"])
        self.assertFalse(result["timed_out"])

    def test_preview_freezes_the_command_and_directory_and_supports_shell_syntax(self):
        folder = self.root / "sub dir"
        folder.mkdir()
        (folder / "source file.txt").write_bytes(b"hello from project\n")
        if os.name == "nt":
            command = 'type "source file.txt" | findstr hello > out.txt && type out.txt'
        else:
            command = 'cat "source file.txt" | grep hello > out.txt && cat out.txt'
        args = {"command": command, "cwd": "sub dir", "timeout_seconds": 600}
        preview, plan = self.engine.preview({"tool": "command", "args": args})
        args["command"] = "echo changed"
        args["cwd"] = "."
        args["timeout_seconds"] = 1
        self.assertFalse((folder / "out.txt").exists())
        self.assertIn(str(engine._system_shell()), preview["detail"])
        self.assertIn("sub dir", preview["detail"])
        self.assertIn("600 秒", preview["detail"])
        self.assertTrue(preview["detail"].endswith(command))
        with patch.dict(os.environ, {"SHELL": "missing-shell", "COMSPEC": "missing-shell"}):
            result = self.engine.execute(plan)
        self.assertEqual((result["cwd"], result["shell"]), ("sub dir", engine._system_shell()))
        self.assertEqual(result["timeout_seconds"], 600)
        self.assertEqual((result["exit_code"], result["timed_out"], result["cancelled"]), (0, False, False))
        self.assertEqual(result["output"].strip(), "hello from project")
        self.assertEqual((folder / "out.txt").read_text().strip(), "hello from project")
        self.assertFalse((self.root / "out.txt").exists())

    def test_rejects_invalid_commands_paths_and_shell_overrides(self):
        for bad in (None, "", "  ", 123, "x\x00y", "x\ny", "\r", "\x1b[1m",
                    "a\u202eb", "a\u2066b", "a\u2028b", "a\ud800b", "茶" * 1400):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(ValueError):
                    self.preview(bad)
        for unsafe in ("../other", "/tmp", ".git", "C:/other"):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                self.preview("echo ok", cwd=unsafe)
        for field in ("shell", "argv", "env", "timeout"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.preview("echo ok", **{field: "override"})
        for invalid in (None, True, False, "45", 1.0, 0, -1, 601, [], {}):
            with self.subTest(timeout=invalid), self.assertRaisesRegex(ValueError, "timeout_seconds"):
                self.preview("echo ok", timeout_seconds=invalid)

    def test_reviewed_timeout_controls_the_runtime_deadline(self):
        command = self.script("import time\ntime.sleep(0.3)\nprint('finished')\n")
        _, longer = self.preview(command, timeout_seconds=3)
        with patch.object(engine, "TASK_TIMEOUT", 0.05):
            completed = self.engine.execute(longer)
        self.assertEqual(completed["timeout_seconds"], 3)
        self.assertFalse(completed["timed_out"])
        self.assertEqual(completed["output"].strip(), "finished")

        command = self.script("import time\ntime.sleep(3)\nprint('past deadline')\n")
        preview, shorter = self.preview(command, timeout_seconds=1)
        self.assertIn("1 秒", preview["detail"])
        expired = self.engine.execute(shorter)
        self.assertEqual(expired["timeout_seconds"], 1)
        self.assertTrue(expired["timed_out"])
        self.assertFalse(expired["cancelled"])
        self.assertNotIn("past deadline", expired["output"])

    def test_replaced_working_directory_requires_new_preview(self):
        folder = self.root / "child"
        folder.mkdir()
        _, plan = self.preview("echo executed > result", cwd="child")
        folder.rename(self.root / "original")
        folder.mkdir()
        with self.assertRaises(ValueError):
            self.engine.execute(plan)
        self.assertFalse((folder / "result").exists())

    def test_directory_swap_during_launch_cannot_redirect_approved_command(self):
        folder = self.root / "child"
        folder.mkdir()
        _, plan = self.preview("echo executed > result", cwd="child")
        run = engine._run_process

        def swap_then_start(*args, **kwargs):
            folder.rename(self.root / "original")
            folder.mkdir()
            return run(*args, **kwargs)

        with patch.object(engine, "_run_process", side_effect=swap_then_start):
            result = self.engine.execute(plan)
        self.assertFalse((folder / "result").exists())
        if os.name == "posix":
            self.assertEqual(result["exit_code"], 0)
            self.assertTrue((self.root / "original" / "result").exists())
        else:
            self.assertNotEqual(result["exit_code"], 0)
            self.assertIn("directory changed", result["output"])

    def test_nonzero_real_exit_and_bounded_tail_include_final_diagnostic(self):
        command = self.script("import sys\nsys.stdout.buffer.write(b'x' * 100000 + b'\\nlast diagnostic\\n')\nsys.exit(7)\n")
        _, plan = self.preview(command, timeout_seconds=45)
        result = self.engine.execute(plan)
        self.assertEqual(result["exit_code"], 7)
        self.assertTrue(result["output_truncated"])
        self.assertLessEqual(len(result["output"].encode()), engine.MAX_OUTPUT)
        self.assertTrue(result["output"].endswith("last diagnostic\n"))
        self.assertFalse(result["timed_out"] or result["cancelled"])
        result["tool"] = "command"
        history = chat.Chat()
        row = history.begin_tool("command")
        history.finish_tool(row, "error", "command", result, json.dumps({"result": result}))
        self.assertTrue(row["result_truncated"])
        self.assertEqual(json.loads(row["result"])["result"]["timeout_seconds"], 45)

    def test_bounded_display_handles_multibyte_and_non_utf8_output(self):
        text, cut = engine._command_output("茶茶".encode()[1:], True)
        self.assertEqual((text, cut), ("茶", True))
        raw = b"\xff" * (engine.MAX_OUTPUT - 5) + b"final"
        text, _ = engine._command_output(raw, False)
        self.assertLessEqual(len(text.encode()), engine.MAX_OUTPUT)
        self.assertTrue(text.endswith("final"))

    def test_cancelling_an_active_command_stops_its_child(self):
        child = "import pathlib,time; time.sleep(1); pathlib.Path('child-finished').touch()"
        command = self.script("import pathlib, subprocess, sys\n"
                              f"child = subprocess.Popen([sys.executable, '-c', {child!r}])\n"
                              "pathlib.Path('child-ready').touch()\nchild.wait()\n")
        _, plan = self.preview(command, timeout_seconds=600)
        self.cancel_after_marker(plan, "child-ready")
        time.sleep(1.1)
        self.assertFalse((self.root / "child-finished").exists())

    def test_cancel_before_and_during_execution_and_timeout(self):
        command = self.script("import os, pathlib, time\npathlib.Path('ready').touch()\n"
                              "os.close(1)\nos.close(2)\ntime.sleep(15)\npathlib.Path('finished').touch()\n")
        preview, plan = self.preview(command)
        self.assertIn("30 秒", preview["detail"])
        cancel = threading.Event()
        cancel.set()
        never_started = self.engine.execute(plan, cancel_event=cancel)
        self.assertIsNone(never_started["exit_code"])
        self.assertTrue(never_started["cancelled"])
        self.assertEqual(never_started["timeout_seconds"], 30)
        self.assertFalse((self.root / "ready").exists())

        self.cancel_after_marker(plan, "ready")
        self.assertFalse((self.root / "finished").exists())
        with patch.object(engine, "TASK_TIMEOUT", 0.25):
            expired = self.engine.execute(plan)
        self.assertTrue(expired["timed_out"])
        self.assertFalse(expired["cancelled"])

    def test_live_output_streaming_and_real_duration(self):
        command = self.script("import sys, time\nprint('stream-one', flush=True)\ntime.sleep(0.03)\nprint('stream-tail', flush=True)\ntime.sleep(0.25)\n")
        _, plan = self.preview(command)
        cancel = threading.Event()
        snapshots = []
        cancel.on_output = lambda text, trunc: snapshots.append((text, trunc))
        result = self.engine.execute(plan, cancel_event=cancel)
        self.assertEqual(result["exit_code"], 0)
        self.assertIsInstance(result["duration_ms"], int)
        self.assertGreaterEqual(result["duration_ms"], 150)
        self.assertTrue(any("stream-one" in text for text, _ in snapshots))
        # Even when followed by a silent sleep, the throttled second burst must flush before exit.
        self.assertTrue(any("stream-tail" in text for text, _ in snapshots))
        # Mid-codepoint UTF-8 split at live tail should stay clean UTF-8.
        partial_utf8 = "中文".encode("utf-8")[:-1]
        self.assertEqual(engine._command_output(partial_utf8, False, live=True), ("中", False))


if __name__ == "__main__":
    unittest.main()
