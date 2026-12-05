import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from localdesk.allowlist import Allowlist, MAX_ALLOWLIST_BYTES, literal_argv, same_binding


def rule(command="git status --short", cwd=".", *, alias="", source="user"):
    return {
        "command": command,
        "cwd": cwd,
        "program": sys.executable,
        "program_identity": [1, 2, 3, 4],
        "directory_identity": [1, 5],
        "alias": alias,
        "source": source,
    }


def v1_rule(command="git status --short", cwd="."):
    return {
        "command": command,
        "cwd": cwd,
        "program": sys.executable,
        "program_identity": [1, 2, 3, 4],
        "directory_identity": [1, 5],
    }


class AllowlistStoreTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name) / "allowlist.json"
        self.store = Allowlist(self.path)

    def test_literal_argv_uses_only_bare_words(self):
        self.assertEqual(literal_argv("  git status   --short  "), ("git", "status", "--short"))
        self.assertEqual(literal_argv("node.exe --flag=value src/main.ts"), ("node.exe", "--flag=value", "src/main.ts"))
        for text in ("", "    ", "./git status", "git\tstatus", "echo café", 'echo "a"',
                     "echo a;b", "echo *.txt", "echo $NAME", "echo a\\b", "echo %NAME%", "echo !NAME!",
                     "echo a\nb", "a" * 4097):
            with self.subTest(text=text[:60]), self.assertRaises(ValueError):
                literal_argv(text)

    def test_v1_compatibility_and_atomic_0600_writeback(self):
        # AC-MERGE-01.3: v1 entries without alias/source load cleanly with defaults
        # and write back atomically with 0o600 permissions.
        legacy_item = v1_rule("git --version", ".")
        self.path.write_text(json.dumps([legacy_item]), encoding="utf-8")
        if os.name == "posix":
            self.path.chmod(0o600)
        loaded = self.store.entries()
        self.assertEqual(loaded, [rule("git --version", ".", alias="", source="user")])
        self.assertTrue(same_binding(loaded[0], legacy_item))

        second = rule("git status --short", ".", alias="Git 状态", source="discovered")
        updated = self.store.add(second)
        self.assertEqual(len(updated), 2)
        self.assertEqual(updated[1]["alias"], "Git 状态")
        self.assertEqual(updated[1]["source"], "discovered")
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.path.lstat().st_mode), 0o600)
        after_remove = self.store.remove("git --version", ".")
        self.assertEqual(after_remove, [second])
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(self.path.lstat().st_mode), 0o600)

    def test_exact_match_and_immediate_revocation_across_instances(self):
        self.assertEqual(self.store.entries(), [])
        self.assertFalse(self.path.exists())
        item = rule(alias="状态检查")
        self.assertEqual(self.store.add(item), [item])
        observer = Allowlist(self.path)
        self.assertEqual(observer.match(item["command"], "."), item)
        self.assertIsNone(observer.match(item["command"], "elsewhere"))
        self.assertIsNone(observer.match(item["command"] + " ", "."))
        self.assertIsNone(observer.match(item["command"] + " --branch", "."))
        self.assertEqual(self.store.remove(item["command"], "."), [])
        self.assertIsNone(observer.match(item["command"], "."))
        self.assertEqual(list(self.path.parent.glob(".allowlist-*")), [])

    def test_delayed_save_cannot_recreate_an_entry_removed_by_another_instance(self):
        item = rule()
        self.store.add(item)
        approved_snapshot = self.store.entries()
        Allowlist(self.path).remove(item["command"], item["cwd"])
        with self.assertRaisesRegex(ValueError, "白名单已变化"):
            self.store.add(item, expected=approved_snapshot)
        self.assertEqual(self.store.entries(), [])
        self.assertEqual(self.store.add(item, expected=[]), [item])

    def test_corruption_fails_closed_and_is_not_overwritten(self):
        item = rule()
        malformed = (
            json.dumps(["git status"]), json.dumps([item, item]),
            json.dumps([{**item, "program_identity": [True, 2, 3, 4]}]),
            json.dumps([{**item, "alias": "a" * 41}]),
            json.dumps([{**item, "source": "untrusted"}]),
            "[" * 1600, " " * (MAX_ALLOWLIST_BYTES + 1),
        )
        for content in malformed:
            with self.subTest(content=content[:60]):
                self.path.write_text(content, encoding="utf-8")
                if os.name == "posix":
                    self.path.chmod(0o600)
                self.assertEqual(self.store.entries(), [])
                self.assertTrue(self.store.warning)
                self.assertIsNone(self.store.match(item["command"], item["cwd"]))
                with self.assertRaises(ValueError):
                    self.store.add(item)
                self.assertEqual(self.path.read_text(encoding="utf-8"), content)

    @unittest.skipUnless(os.name == "posix", "requires POSIX permission bits")
    def test_writable_by_others_or_linked_file_is_untrusted(self):
        self.store.add(rule())
        self.path.chmod(0o666)
        self.assertEqual(self.store.entries(), [])
        self.path.chmod(0o600)
        original = self.path.rename(self.path.with_name("original.json"))
        self.path.symlink_to(original)
        self.assertEqual(self.store.entries(), [])

    @unittest.skipUnless(os.name == "posix", "requires POSIX permission bits and symlinks")
    def test_untrusted_configuration_directory_cannot_grant_rules(self):
        root = self.path.parent
        item = rule()
        store = Allowlist(root / "project" / "rules.json")
        self.assertEqual(store.entries(), [])
        self.assertEqual(store.add(item), [item])
        store.path.parent.chmod(0o777)
        try:
            self.assertIsNone(store.match(item["command"], item["cwd"]))
            with self.assertRaisesRegex(ValueError, "配置目录"):
                store.add(item)
        finally:
            store.path.parent.chmod(0o700)

        config = root / ".gemini-local-desk"
        config.mkdir(mode=0o700)
        parent = config / "allowlists"
        target = root / "project"
        parent.symlink_to(target, target_is_directory=True)
        redirected = Allowlist(parent / "rules.json")
        self.assertIsNone(redirected.match(item["command"], item["cwd"]))
        with self.assertRaisesRegex(ValueError, "配置目录"):
            redirected.add(item)
        parent.unlink()
        config.rmdir()
        original = root / "config-elsewhere"
        actual = Allowlist(original / "allowlists" / "rules.json")
        actual.add(item)
        config.symlink_to(original, target_is_directory=True)
        self.assertIsNone(redirected.match(item["command"], item["cwd"]))
        with self.assertRaisesRegex(ValueError, "配置目录"):
            redirected.add(item)
        self.assertEqual(actual.entries(), [item])

    def test_concurrent_process_updates_preserve_every_rule(self):
        script = """
import sys
from localdesk.allowlist import Allowlist

store = Allowlist(sys.argv[1])
for i in range(10):
    store.add({"command": f"echo {sys.argv[2]}-{i}", "cwd": ".", "program": sys.executable,
               "program_identity": [1, 2, 3, 4], "directory_identity": [1, 5]})
"""
        processes = [subprocess.Popen([sys.executable, "-c", script, str(self.path), label],
                                      cwd=Path(__file__).resolve().parents[1])
                     for label in ("first", "second")]
        for process in processes:
            self.addCleanup(process.wait)
            self.addCleanup(self.stop_process, process)
        self.assertEqual([process.wait(timeout=20) for process in processes], [0, 0])
        self.assertEqual({item["command"] for item in self.store.entries()},
                         {f"echo {label}-{i}" for label in ("first", "second") for i in range(10)})

    @staticmethod
    def stop_process(process):
        if process.poll() is None:
            process.kill()
