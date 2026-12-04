"""Review and execution boundaries for workspace command authorization."""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from localdesk.__main__ import workspace_allowlist_path
from localdesk.engine import Engine
from localdesk.server import DeskServer


@unittest.skipUnless(shutil.which("git"), "requires the locally installed Git executable")
class DeskAllowlistTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "workspace"
        self.root.mkdir()
        (self.root / "src").mkdir()
        with patch("pathlib.Path.home", return_value=Path(temporary.name)):
            self.store = workspace_allowlist_path(self.root)
            self.other_store = workspace_allowlist_path(self.root.parent / "other")
        self.server = self.make_server()
        self.bridge = self.call("bridge/start", kind="web")["id"]

    def make_server(self, store=None):
        server = DeskServer(Engine(self.root, {}), self.root, {},
                            allowlist_path=self.store if store is None else store)
        self.addCleanup(server.server_close)
        return server

    def call(self, route, **fields):
        return self.server.dispatch("/api/" + route, fields)

    @staticmethod
    def command(command="git --version", **options):
        return json.dumps({"tool": "command", "args": {"command": command, **options}})

    def request(self, key, command="git --version", **options):
        return self.call("bridge/request", bridge=self.bridge, id=key, text=self.command(command, **options))

    def acknowledge(self, key):
        self.call("bridge/ack", bridge=self.bridge, id=key)

    def approve(self, preview, **args):
        return self.call("execute", id=preview["id"], **args)["result"]

    def test_empty_workspace_starts_with_per_command_approval_in_every_mode(self):
        self.assertEqual(self.call("session")["allowlist"], [])
        self.assertFalse(self.store.exists())
        for mode in ("ask", "read", "write", "all"):
            with self.subTest(mode=mode):
                self.call("policy", mode=mode)
                requested = self.request(mode)
                self.assertEqual(requested["state"], "pending")
                self.call("cancel", id=requested["preview"]["id"])
                self.acknowledge(mode)

    def test_preset_requires_an_explicit_add_and_preserves_existing_rules(self):
        session = self.call("session")
        presets = {entry["id"]: entry for entry in session["allowlist_presets"]}
        commands = presets["git-inspect"]["commands"]
        self.assertEqual(session["allowlist"], [])
        self.assertIn("git --version", commands)
        self.assertTrue(Path(presets["git-inspect"]["programs"]["git --version"]).is_absolute())
        self.assertFalse(self.store.exists())
        for invalid in ({}, "unknown"):
            with self.subTest(preset=invalid), self.assertRaises(ValueError):
                self.call("allowlist/add-preset", preset=invalid)

        original, = self.call("allowlist/add", entry="git --version", cwd="src")["allowlist"]
        with patch.object(self.server.engine, "execute") as execute:
            result = self.call("allowlist/add-preset", preset="git-inspect")
            self.assertEqual((result["added"], result["skipped"]), (len(commands), 0))
            self.assertEqual(result["allowlist"][0], original)
            repeat = self.call("allowlist/add-preset", preset="git-inspect")
            self.assertEqual((repeat["added"], repeat["skipped"]), (0, len(commands)))
            execute.assert_not_called()
        self.assertEqual(self.make_server().dispatch("/api/session", {})["allowlist"], result["allowlist"])

        help_request = json.dumps({"tool": "tool_help", "args": {"tool": "command"}})
        self.assertNotIn("registered_presets", self.call("preview", text=help_request)["result"])
        self.call("policy", mode="all")
        help_result = self.call("preview", text=help_request)["result"]
        self.assertEqual(help_result["registered_presets"], {"cwd": ".", "commands": commands})
        result = json.loads(self.request("allowed-preset")["reply"])["result"]
        self.assertEqual((result["exit_code"], result["authorization"]), (0, "allowlist"))
        self.acknowledge("allowed-preset")
        self.call("allowlist/remove", entry="git --version")
        self.assertEqual(self.request("removed-preset")["state"], "pending")

    def test_explicit_git_grant_runs_git_chains_and_leaves_shell_requests_pending(self):
        self.assertFalse(self.call("session")["git_auto"])
        with self.assertRaises(ValueError):
            self.call("git-auto", enabled=True)
        self.call("policy", mode="all")
        self.assertTrue(self.call("git-auto", enabled=True)["git_auto"])
        self.assertFalse(self.make_server().dispatch("/api/session", {})["git_auto"])
        self.assertFalse(self.store.exists())

        def run(key, command):
            result = json.loads(self.request(key, command)["reply"])["result"]
            self.assertEqual(result["authorization"], "git")
            self.acknowledge(key)
            return result

        result = run("git-init", "git init -q && git status --short && git --version")
        self.assertEqual(result["exit_code"], 0, result["output"])
        self.assertTrue((self.root / ".git").is_dir())
        self.assertIn("git version", result["output"])
        failed = run("git-first-failure", "git rev-parse --verify refs/heads/nonexistent && git --version")
        self.assertNotEqual(failed["exit_code"], 0)
        self.assertNotIn("git version", failed["output"])

        for index, command in enumerate(("git status && echo review", "git status | cat", "git -C .. status",
                                          "git config user.name example", "git submodule foreach 'git status'")):
            key = f"git-review-{index}"
            with self.subTest(command=command):
                pending = self.request(key, command)
                self.assertEqual(pending["state"], "pending")
                self.call("cancel", id=pending["preview"]["id"])
                self.acknowledge(key)
        self.assertIn("id", self.call("preview", text=self.command()))
        self.call("policy", mode="read")
        self.assertEqual(self.request("git-in-read")["state"], "pending")

    def test_revoking_git_before_start_invalidates_the_specific_grant(self):
        self.call("policy", mode="all")
        self.call("git-auto", enabled=True)
        perform = self.server._perform

        def revoke(op, reply_to_transport):
            self.call("git-auto", enabled=False)
            self.call("git-auto", enabled=True)
            return perform(op, reply_to_transport)

        with patch.object(self.server, "_perform", side_effect=revoke), patch.object(self.server.engine, "execute") as execute:
            result = json.loads(self.request("stale-git-grant")["reply"])["result"]
            self.assertFalse(result["executed"])
            self.assertIn("Git授权已变化", result["error"])
            execute.assert_not_called()

    def test_batch_uses_git_grant_per_item_and_resumes_after_shell_review(self):
        self.call("policy", mode="all")
        self.call("git-auto", enabled=True)
        requests = [
            json.loads(self.command("git init -q && git --version")),
            json.loads(self.command("git status --short")),
            json.loads(self.command("echo review")),
            {"tool": "list", "args": {"path": "."}},
        ]
        reply = self.call("bridge/request", bridge=self.bridge, id="git-batch", text=json.dumps(requests))
        self.assertEqual(reply["state"], "pending")
        self.assertEqual((reply["preview"]["index"], reply["preview"]["total"]), (3, 4))
        self.assertEqual(reply["preview"]["command"], "echo review")
        self.assertTrue((self.root / ".git").is_dir())
        self.call("cancel", id=reply["preview"]["id"])
        settled = self.call("bridge/request", bridge=self.bridge, id="git-batch", text=json.dumps(requests))
        first, second, shell, listing = [element["result"] for element in json.loads(settled["reply"])["results"]]
        for result in (first, second):
            self.assertEqual((result["authorization"], result["exit_code"]), ("git", 0))
        self.assertTrue(shell["cancelled"])
        self.assertIn({"name": "src", "type": "dir"}, listing["entries"])
        self.assertIsNone(self.call("session")["command"])

    def test_batch_help_matches_single_help_and_reviews_batched_commands(self):
        self.call("allowlist/add-preset", preset="git-inspect")
        self.call("policy", mode="all")
        help_item = {"tool": "tool_help", "args": {"tool": "command"}}
        single = self.call("bridge/request", bridge=self.bridge, id="single-help", text=json.dumps(help_item))
        help_result = json.loads(single["reply"])["result"]
        self.assertIn("git --version", help_result["registered_presets"]["commands"])
        self.acknowledge("single-help")

        with patch.object(self.server.engine, "execute") as execute:
            batch = self.call("bridge/request", bridge=self.bridge, id="batch-help", text=json.dumps([help_item, help_item]))
            self.assertEqual([item["result"] for item in json.loads(batch["reply"])["results"]], [help_result] * 2)
            self.acknowledge("batch-help")
            mixed = self.call("bridge/request", bridge=self.bridge, id="batch-command",
                              text=json.dumps([help_item, json.loads(self.command("echo not-authorized"))]))
            # A JSON-form command is admissible in a batch; an unauthorized one
            # still gets its own review card and runs nothing before approval.
            self.assertEqual(mixed["state"], "pending")
            self.assertEqual(mixed["preview"]["tool"], "command")
            execute.assert_not_called()
            self.call("cancel", id=mixed["preview"]["id"])
            self.acknowledge("batch-command")

    def test_preset_fails_entirely_if_previewed_program_changes(self):
        bind = self.server._bind_allowlist_rule

        def changed(command, cwd):
            rule = bind(command, cwd)
            if " branch --show-current" in command:
                rule["program_identity"][2] += 1
            return rule

        with patch.object(self.server, "_bind_allowlist_rule", side_effect=changed):
            with self.assertRaisesRegex(ValueError, "已变化"):
                self.call("allowlist/add-preset", preset="git-inspect")
        self.assertEqual(self.call("session")["allowlist"], [])
        self.assertFalse(self.store.exists())

    def test_git_presets_run_as_fixed_local_inspections(self):
        git = self.server.allowlist_presets["git-inspect"][2][0]["program"]
        with patch.dict(os.environ, {"GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_GLOBAL": os.devnull}):
            if subprocess.run([git, "--no-lazy-fetch", "--version"], capture_output=True).returncode:
                self.skipTest("installed Git does not support disabling lazy fetch")
            subprocess.run([git, "init", "-q", "--template="], cwd=self.root, check=True, capture_output=True)
            tracked = self.root / "tracked.txt"
            tracked.write_text("tracked\n", encoding="utf-8")
            subprocess.run([git, "add", "tracked.txt"], cwd=self.root, check=True, capture_output=True)
            subprocess.run([git, "-c", "user.name=Desk Test", "-c", "user.email=desk@example.invalid",
                            "commit", "-qm", "initial"], cwd=self.root, check=True, capture_output=True)
            tracked.write_text("changed\n", encoding="utf-8")
            (self.root / "untracked.txt").write_text("untracked\n", encoding="utf-8")
            index = self.root / ".git" / "index"
            previous = index.read_bytes(), index.stat().st_mtime_ns
            for preset in ("git-inspect", "git-status"):
                _, _, rules = self.server.allowlist_presets[preset]
                for rule in rules:
                    with self.subTest(command=rule["command"]):
                        _, command = self.server.engine.preview({"tool": "command", "args": {"command": rule["command"]}})
                        result = self.server.engine.execute(self.server.engine.bind_direct_command(command))
                        self.assertEqual(result["exit_code"], 0, result["output"])
                        if preset == "git-status":
                            self.assertIn(" M tracked.txt", result["output"])
                            self.assertIn("?? untracked.txt", result["output"])
            self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), previous)

    def test_explicit_rule_checks_exact_arguments_directory_and_mode(self):
        rule, = self.call("allowlist/add", entry="git --version", cwd="src")["allowlist"]
        self.assertEqual((rule["command"], rule["cwd"]), ("git --version", "src"))
        self.assertTrue(Path(rule["program"]).is_absolute())
        self.assertNotIn("program_identity", rule)
        for mode in ("ask", "read", "write"):
            self.call("policy", mode=mode)
            request = self.request(mode, cwd="src")
            self.assertEqual(request["state"], "pending")
            self.call("cancel", id=request["preview"]["id"])
            self.acknowledge(mode)
        self.call("policy", mode="all")
        cases = (("different-args", "git --version --help", {"cwd": "src"}),
                 ("different-dir", "git --version", {}),
                 ("longer-timeout", "git --version", {"cwd": "src", "timeout_seconds": 31}),
                 ("different-spacing", "git  --version", {"cwd": "src"}))
        for key, text, options in cases:
            with self.subTest(key=key):
                reply = self.request(key, text, **options)
                self.assertEqual(reply["state"], "pending")
                self.call("cancel", id=reply["preview"]["id"])
                self.acknowledge(key)
        key = "allowed"
        result = json.loads(self.request(key, cwd="src")["reply"])["result"]
        self.assertEqual((result["exit_code"], result["authorization"]), (0, "allowlist"))
        self.assertTrue(result["output"].startswith("git version "))
        self.acknowledge(key)

    def test_manual_preview_is_inert_and_an_approved_ticket_runs_once(self):
        self.call("policy", mode="all")
        self.call("allowlist/add", entry="git --version")
        with patch.object(self.server.engine, "execute", wraps=self.server.engine.execute) as execute:
            preview = self.call("preview", text=self.command())
            execute.assert_not_called()
            self.assertEqual(self.approve(preview)["exit_code"], 0)
            with self.assertRaises(ValueError):
                self.approve(preview)
            self.assertEqual(execute.call_count, 1)

    def test_remember_uses_verified_ticket_and_only_successful_execution(self):
        self.call("policy", mode="all")
        stale = self.call("preview", text=self.command())
        self.server.pending[stale["id"]].expires = 0
        with self.assertRaises(ValueError):
            self.approve(stale, remember=True)
        self.assertEqual(self.call("session")["allowlist"], [])
        preview = self.call("preview", text=self.command("git status"))
        self.assertTrue(preview["whitelistable"])
        outcome = self.approve(preview, remember=True)
        self.assertNotEqual(outcome["exit_code"], 0)  # The fixture has no Git repository.
        self.assertEqual(self.call("session")["allowlist"], [])
        preview = self.call("preview", text=self.command())
        self.assertTrue(preview["whitelistable"])
        outcome = self.approve(preview, remember=True)
        self.assertEqual(outcome["exit_code"], 0)
        self.assertIs(outcome["allowlist_saved"], True)
        self.assertEqual([rule["command"] for rule in self.call("session")["allowlist"]], ["git --version"])

    def test_scope_reload_and_revocation_apply_to_running_workbench_instances(self):
        first = self.make_server()
        self.call("allowlist/add", entry="git --version")
        self.assertEqual(len(first.dispatch("/api/session", {})["allowlist"]), 1)
        other = self.make_server(store=self.other_store)
        self.assertEqual(other.dispatch("/api/session", {})["allowlist"], [])
        first.dispatch("/api/allowlist/remove", {"entry": "git --version"})
        self.call("policy", mode="all")
        self.assertEqual(self.request("revoked")["state"], "pending")
        self.assertEqual(self.call("session")["allowlist"], [])

    def test_rule_revoked_elsewhere_is_not_recreated_by_delayed_remember(self):
        self.call("policy", mode="all")
        self.call("allowlist/add", entry="git --version")
        other = self.make_server()
        preview = self.call("preview", text=self.command())
        execute = self.server.engine.execute

        def revoke_then_finish(plan, *, cancel_event):
            other.dispatch("/api/allowlist/remove", {"entry": "git --version"})
            return execute(plan, cancel_event=cancel_event)

        with patch.object(self.server.engine, "execute", side_effect=revoke_then_finish):
            result = self.approve(preview, remember=True)
        self.assertEqual(result["exit_code"], 0)
        self.assertIs(result["allowlist_saved"], False)
        self.assertEqual(self.call("session")["allowlist"], [])

    def test_rule_binds_to_current_directory_and_program_identity(self):
        self.call("allowlist/add", entry="git --version", cwd="src")
        (self.root / "src").rename(self.root / "src-old")
        (self.root / "src").mkdir()
        self.call("policy", mode="all")
        changed = self.request("new-directory", cwd="src")
        self.assertEqual(changed["state"], "pending")
        self.call("cancel", id=changed["preview"]["id"])
        self.acknowledge("new-directory")
        self.call("allowlist/add", entry="git --version")
        original = self.server.engine.bind_direct_command

        def updated_program(plan):
            pinned = original(plan)
            identity = (*pinned.program_identity[:-1], pinned.program_identity[-1] + 1)
            return replace(pinned, program_identity=identity)
        with patch.object(self.server.engine, "bind_direct_command", side_effect=updated_program):
            self.assertEqual(self.request("changed-executable")["state"], "pending")

    def test_busy_execution_falls_back_to_individual_approval(self):
        self.call("policy", mode="all")
        self.call("allowlist/add", entry="git --version")
        with self.server.execution_lock:
            self.assertEqual(self.request("busy")["state"], "pending")

    def test_auto_command_has_cancelable_activity_and_no_duplicate_execution(self):
        self.call("policy", mode="all")
        self.call("allowlist/add", entry="git --version")
        started = threading.Event()
        def hold(plan, *, cancel_event):
            self.assertTrue(plan.argv)
            started.set()
            self.assertTrue(cancel_event.wait(3))
            return {"output": "", "exit_code": None, "timed_out": False,
                    "cancelled": True, "output_truncated": False}
        with patch.object(self.server.engine, "execute", side_effect=hold) as execute, ThreadPoolExecutor() as pool:
            running = pool.submit(self.request, "auto")
            self.assertTrue(started.wait(3))
            activity = self.call("overview")["command"]
            self.assertEqual(activity["authorization"], "allowlist")
            self.assertEqual(self.request("auto")["state"], "pending")
            self.call("command/stop", id=activity["id"])
            self.assertEqual(running.result(timeout=4)["state"], "done")
            self.assertEqual(execute.call_count, 1)

    def test_revocation_before_start_leaves_the_command_unexecuted(self):
        self.call("policy", mode="all")
        self.call("allowlist/add", entry="git --version")
        perform = self.server._perform
        def revoke(operation, *args, **kwargs):
            self.call("allowlist/remove", entry="git --version")
            return perform(operation, *args, **kwargs)
        with patch.object(self.server, "_perform", side_effect=revoke), \
             patch.object(self.server.engine, "execute", wraps=self.server.engine.execute) as execute:
            feedback = self.request("revoked-before-execution")
            execute.assert_not_called()
        if feedback["state"] == "done":
            self.assertIs(json.loads(feedback["reply"])["result"]["executed"], False)
        else:
            self.assertEqual(feedback["state"], "pending")
            self.assertIn("preview", feedback)
        self.assertIsNone(self.call("overview")["command"])
