"""Review and execution boundaries for workspace command authorization."""
import json
import shutil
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
