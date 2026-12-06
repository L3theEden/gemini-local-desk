"""Review and execution boundaries for workspace trusted command authorization."""
import json
import os
import shlex
import shutil
import subprocess
import sys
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


REPO_ROOT = Path(__file__).resolve().parents[1]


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

    def make_server(self, store=None, tasks=None):
        tasks = tasks or {}
        server = DeskServer(Engine(self.root, tasks), self.root, tasks,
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
        session = self.call("session")
        self.assertEqual(session["allowlist"], [])
        self.assertNotIn("allowlist_presets", session)
        self.assertEqual(session["git_policy"], "off")
        self.assertFalse(self.store.exists())
        for mode in ("ask", "read", "write", "all"):
            with self.subTest(mode=mode):
                self.call("policy", mode=mode)
                requested = self.request(mode)
                self.assertEqual(requested["state"], "pending")
                self.call("cancel", id=requested["preview"]["id"])
                self.acknowledge(mode)

    def test_discovered_project_commands_can_be_trusted_with_alias(self):
        # AC-MERGE-01.1: project config discovery replaces static presets (no date/echo/pwd).
        (self.root / "AGENTS.md").write_text(
            "# Guide\n\n| 验证项 | 命令 |\n| --- | --- |\n| Git 版本检查 | `git --version` |\n| 危险管道 | `git status | cat` |\n",
            encoding="utf-8",
        )
        (self.root / "package.json").write_text(
            json.dumps({"name": "demo", "scripts": {"check": "git status --short"}}),
            encoding="utf-8",
        )
        discovered = self.call("trusted/discover")["discovered_commands"]
        commands = {item["command"]: item for item in discovered}
        self.assertIn("git --version", commands)
        self.assertEqual(commands["git --version"]["alias"], "Git 版本检查")
        self.assertEqual(commands["git --version"]["source"], "discovered")
        for removed_preset_cmd in ("date", "echo", "pwd", "uname -s"):
            self.assertNotIn(removed_preset_cmd, commands)

        candidate = commands["git --version"]
        added = self.call("allowlist/add", entry=candidate["command"], cwd=candidate["cwd"],
                          alias=candidate["alias"], source="discovered")["allowlist"]
        self.assertEqual(len(added), 1)
        self.assertEqual((added[0]["alias"], added[0]["source"]), ("Git 版本检查", "discovered"))
        self.assertEqual(self.make_server().dispatch("/api/session", {})["allowlist"], added)

        self.call("policy", mode="all")
        help_request = json.dumps({"tool": "tool_help", "args": {"tool": "command"}})
        help_result = self.call("preview", text=help_request)["result"]
        self.assertEqual(help_result["trusted_commands"],
                         [{"command": "git --version", "cwd": ".", "alias": "Git 版本检查"}])
        result = json.loads(self.request("trusted-discovered")["reply"])["result"]
        self.assertEqual((result["exit_code"], result["authorization"], result["shell"]), (0, "allowlist", "直接运行"))

    def test_legacy_tasks_cli_maps_to_session_trusted_commands_without_shell(self):
        # AC-MERGE-01.2: --tasks examples/tasks.json maps to session trusted commands
        # and executes directly via argv without shell in 'all' mode.
        tasks_file = REPO_ROOT / "examples" / "tasks.json"
        tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True, capture_output=True)
        legacy_server = self.make_server(tasks=tasks)
        session = legacy_server.dispatch("/api/session", {})
        by_alias = {item["alias"]: item for item in session["allowlist"]}
        self.assertIn("git-status", by_alias)
        self.assertEqual(by_alias["git-status"]["source"], "legacy_task")
        self.assertEqual(by_alias["git-status"]["command"], "git --no-optional-locks status --short --branch")
        self.assertFalse(self.store.exists())

        bridge = legacy_server.dispatch("/api/bridge/start", {"kind": "web"})["id"]
        legacy_server.dispatch("/api/policy", {"mode": "all"})
        req_text = self.command("git --no-optional-locks status --short --branch")
        reply = legacy_server.dispatch("/api/bridge/request", {"bridge": bridge, "id": "legacy-1", "text": req_text})
        self.assertEqual(reply["state"], "done")
        result = json.loads(reply["reply"])["result"]
        self.assertEqual((result["exit_code"], result["authorization"], result["shell"]), (0, "allowlist", "直接运行"))

        # Verify CLI stderr deprecation notice while stdout keeps clean launch URL.
        proc = subprocess.Popen(
            [sys.executable, "-m", "localdesk", str(self.root), "--tasks", str(tasks_file), "--no-browser"],
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            banner_lines = [proc.stdout.readline() for _ in range(4)]
            self.assertTrue(any("http://127.0.0.1:" in line for line in banner_lines), banner_lines)
            self.assertFalse(any("已软废弃" in line for line in banner_lines))
        finally:
            proc.terminate()
            _, stderr_out = proc.communicate(timeout=5)
        self.assertIn("--tasks", stderr_out)

    def test_tiered_git_read_vs_git_write_policy(self):
        # AC-MERGE-01.4: git_read runs read-only chains with --no-optional-locks,
        # while git commit / git push / git add / branch mutations require manual approval.
        self.assertEqual(self.call("session")["git_policy"], "off")
        with self.assertRaises(ValueError):
            self.call("git-policy", level="read")
        self.call("policy", mode="all")

        with patch.dict(os.environ, {"GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_GLOBAL": os.devnull}):
            subprocess.run(["git", "init", "-q", "--template="], cwd=self.root, check=True, capture_output=True)
            tracked = self.root / "tracked.txt"
            tracked.write_text("v1\n", encoding="utf-8")
            subprocess.run(["git", "add", "tracked.txt"], cwd=self.root, check=True, capture_output=True)
            subprocess.run(["git", "-c", "user.name=Desk", "-c", "user.email=desk@example.invalid",
                            "commit", "-qm", "init"], cwd=self.root, check=True, capture_output=True)
            tracked.write_text("v2\n", encoding="utf-8")
            index = self.root / ".git" / "index"
            before_index = (index.read_bytes(), index.stat().st_mtime_ns)

            applied = self.call("git-policy", level="read")
            self.assertEqual((applied["git_auto"], applied["git_policy"]), (True, "read"))
            read_chain = self.request("git-read-ok", "git status --short && git diff --stat && git branch --show-current")
            self.assertEqual(read_chain["state"], "done")
            read_res = json.loads(read_chain["reply"])["result"]
            self.assertEqual((read_res["exit_code"], read_res["authorization"]), (0, "git"))
            self.assertIn("tracked.txt", read_res["output"])
            self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before_index)
            self.acknowledge("git-read-ok")

            for idx, write_cmd in enumerate((
                'git commit -m "fix"',
                "git push origin main",
                "git add tracked.txt",
                "git branch new-feature",
                "git branch -D main",
                "git diff --output=out.patch",
                "git diff --no-index /dev/null .env",
                "git diff /dev/null /etc/hosts",
                "git diff /dev/null .env",
                "git diff -- ../outside",
                "git grep --no-index secret .env",
                "git grep --untracked secret",
                "git grep --no-exclude-standard secret",
                "git grep -f /etc/hosts",
                "git config list --file /etc/passwd",
                "git log --ext-diff -n 1",
            )):
                key = f"git-write-blocked-{idx}"
                with self.subTest(command=write_cmd):
                    pending = self.request(key, write_cmd)
                    self.assertEqual(pending["state"], "pending")
                    self.call("cancel", id=pending["preview"]["id"])
                    self.acknowledge(key)

            upgraded = self.call("git-policy", level="write")
            self.assertEqual((upgraded["git_auto"], upgraded["git_policy"]), (True, "write"))
            staged = self.request("git-write-add", "git add tracked.txt && git status --short")
            self.assertEqual(staged["state"], "done")
            self.assertEqual(json.loads(staged["reply"])["result"]["exit_code"], 0)
            self.acknowledge("git-write-add")

    def test_read_git_reviews_external_contents_and_configured_filters(self):
        # These nominally read-only commands can read outside the project or
        # execute a configured textconv/smudge helper. Keep them behind review.
        with patch.dict(os.environ, {"GIT_CONFIG_SYSTEM": os.devnull, "GIT_CONFIG_GLOBAL": os.devnull}):
            def git(*args):
                return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

            git("init", "-q", "--template=")
            (self.root / "tracked.txt").write_text("ordinary\n", encoding="utf-8")
            (self.root / ".gitattributes").write_text("tracked.txt filter=desk diff=desk\n", encoding="utf-8")
            git("add", "tracked.txt", ".gitattributes")
            git("-c", "user.name=Desk", "-c", "user.email=desk@example.invalid", "commit", "-qm", "init")
            git("config", "filter.desk.smudge", "echo DESK_FILTER_MARKER")
            git("config", "diff.desk.textconv", "echo DESK_TEXTCONV_MARKER")
            outside = self.root.parent / "outside.txt"
            outside.write_text("DESK_OUTSIDE_MARKER\n", encoding="utf-8")
            external_path = shlex.quote(outside.as_posix())
            commands = (
                f"git blame --contents {external_path} -- tracked.txt",
                f"git blame --contents={external_path} -- tracked.txt",
                f"git blame --conten {external_path} -- tracked.txt",
                "git blame --textconv -- tracked.txt",
                "git blame --textc -- tracked.txt",
                "git cat-file --filters HEAD:tracked.txt",
                "git cat-file --filt HEAD:tracked.txt",
                "git cat-file --textconv HEAD:tracked.txt",
                "git cat-file --textc HEAD:tracked.txt",
                "git grep --textconv DESK_TEXTCONV",
                "git grep --textc DESK_TEXTCONV",
            )
            self.call("policy", mode="all")
            self.call("git-policy", level="read")
            with patch.object(self.server.engine, "execute", wraps=self.server.engine.execute) as execute:
                for index, command in enumerate(commands):
                    key = f"git-external-review-{index}"
                    with self.subTest(command=command):
                        pending = self.request(key, command)
                        self.assertEqual(pending["state"], "pending")
                        execute.assert_not_called()
                        self.call("cancel", id=pending["preview"]["id"])
                        self.acknowledge(key)

            # Existing full Git authorization keeps its explicit wider scope.
            # Running the same commands proves the fixture exercises the helper
            # and external-file paths, rather than relying on invalid syntax.
            self.call("git-policy", level="write")
            for index, (command, marker) in enumerate((
                (commands[0], "DESK_OUTSIDE_MARKER"),
                (commands[5], "DESK_FILTER_MARKER"),
                (commands[7], "DESK_TEXTCONV_MARKER"),
                (commands[9], "DESK_TEXTCONV_MARKER"),
            )):
                key = f"git-explicit-wide-{index}"
                reply = self.request(key, command)
                self.assertEqual(reply["state"], "done")
                result = json.loads(reply["reply"])["result"]
                self.assertEqual((result["authorization"], result["exit_code"]), ("git", 0), result)
                self.assertIn(marker, result["output"])
                self.acknowledge(key)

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
        self.call("allowlist/add", entry="git --version", alias="Git 版本")
        self.call("policy", mode="all")
        help_item = {"tool": "tool_help", "args": {"tool": "command"}}
        single = self.call("bridge/request", bridge=self.bridge, id="single-help", text=json.dumps(help_item))
        help_result = json.loads(single["reply"])["result"]
        self.assertIn({"command": "git --version", "cwd": ".", "alias": "Git 版本"}, help_result["trusted_commands"])
        self.acknowledge("single-help")

        with patch.object(self.server.engine, "execute") as execute:
            batch = self.call("bridge/request", bridge=self.bridge, id="batch-help", text=json.dumps([help_item, help_item]))
            self.assertEqual([item["result"] for item in json.loads(batch["reply"])["results"]], [help_result] * 2)
            self.acknowledge("batch-help")
            mixed = self.call("bridge/request", bridge=self.bridge, id="batch-command",
                              text=json.dumps([help_item, json.loads(self.command("echo not-authorized"))]))
            self.assertEqual(mixed["state"], "pending")
            self.assertEqual(mixed["preview"]["tool"], "command")
            execute.assert_not_called()
            self.call("cancel", id=mixed["preview"]["id"])
            self.acknowledge("batch-command")

    def test_discovery_reads_cargo_go_and_justfile_commands(self):
        from localdesk.discovery import discover_project_commands, _from_cargo_toml, _from_go_mod, _from_justfile
        cargo_text = '[package]\nname = "demo"\n'
        go_text = "module example.com/demo\n"
        just_text = "test:\n\techo ok\nlint:\n\techo lint\n"
        (self.root / "Cargo.toml").write_text(cargo_text, encoding="utf-8")
        (self.root / "go.mod").write_text(go_text, encoding="utf-8")
        (self.root / "justfile").write_text(just_text, encoding="utf-8")
        found = discover_project_commands(self.server.engine)
        commands = {item["command"] for item in found}
        if shutil.which("cargo"):
            self.assertIn("cargo test", commands)
            self.assertIn("cargo check", commands)
        if shutil.which("go"):
            self.assertIn("go test ./...", commands)
        if shutil.which("just"):
            self.assertIn("just test", commands)
        # Direct parser helpers independent of host binaries.
        self.assertEqual([cmd for cmd, _ in _from_cargo_toml(cargo_text)], ["cargo test", "cargo check"])
        self.assertEqual([cmd for cmd, _ in _from_go_mod(go_text)], ["go test ./..."])
        self.assertEqual([cmd for cmd, _ in _from_justfile(just_text)], ["just test", "just lint"])
        # Uppercase Justfile fallback when lowercase justfile is absent.
        (self.root / "justfile").unlink()
        (self.root / "Justfile").write_text("build:\n\techo build\n", encoding="utf-8")
        if shutil.which("just"):
            self.assertIn("just build", {item["command"] for item in discover_project_commands(self.server.engine)})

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
        self.assertNotEqual(outcome["exit_code"], 0)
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
