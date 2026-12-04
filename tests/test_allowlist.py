import json
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from localdesk import relay
from localdesk.__main__ import seed_default_allowlist
from localdesk.engine import Engine
from localdesk.server import DeskServer, RequestError


def request(tool, **args):
    return json.dumps({"tool": tool, "args": args})


class MatcherTests(unittest.TestCase):
    def test_guard_symbols_block_every_auto_match(self):
        for symbol in ";|&<>^%`":
            with self.subTest(symbol=symbol):
                self.assertFalse(relay.allowlist_matches(["echo hi"], f"echo hi {symbol} rm -rf /"))
                self.assertFalse(relay.allowlist_matches(["echo"], f"echo{symbol}x"))
        self.assertFalse(relay.allowlist_matches(["echo"], "echo $(pwd)"))
        self.assertFalse(relay.allowlist_matches(["echo"], "echo a;b"))

    def test_plain_variable_without_substitution_still_matches(self):
        self.assertTrue(relay.allowlist_matches(["echo $HOME"], "echo $HOME extra"))
        self.assertTrue(relay.allowlist_matches(["printenv"], "printenv PATH"))

    def test_prefix_match_requires_exact_leading_tokens(self):
        self.assertTrue(relay.allowlist_matches(["git status"], "git status --short"))
        self.assertTrue(relay.allowlist_matches(["git status"], "  git\tstatus  "))
        self.assertFalse(relay.allowlist_matches(["git status"], "git push"))
        self.assertFalse(relay.allowlist_matches(["git status"], "git statusx"))
        self.assertFalse(relay.allowlist_matches(["git status"], "git"))
        self.assertFalse(relay.allowlist_matches(["echo hi there"], "echo hi"))
        self.assertFalse(relay.allowlist_matches([], "echo hi"))

    def test_entry_validation(self):
        self.assertEqual(relay.validate_allowlist_entry("  git status "), "git status")
        self.assertEqual(relay.validate_allowlist_entry("echo $HOME"), "echo $HOME")
        for bad in ("", "   ", 5, None, "echo;ls", "a|b", "a&b", "a<b", "a>b", "a^b", "a%b",
                    "a`b", "$(x", "a\nb", "a‮b", "x" * 4097):
            with self.subTest(bad=bad):
                self.assertRaises(ValueError, relay.validate_allowlist_entry, bad)


class StoreTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.directory = Path(work.name)

    def test_round_trip_creates_parents_and_leaves_no_temporary_files(self):
        path = self.directory / "nested" / "allowlist.json"
        entries = ["git status", "回显 测试"]
        relay.save_allowlist(path, entries)
        self.assertEqual(relay.load_allowlist(path), entries)
        self.assertEqual(list(path.parent.glob("*.tmp")), [])
        self.assertEqual(json.loads(path.read_text("utf-8")), entries)

    def test_missing_file_loads_empty_and_bad_files_are_rejected(self):
        self.assertEqual(relay.load_allowlist(self.directory / "missing.json"), [])
        for content, reason in (("{broken", "corrupt"), ('{"a": 1}', "not a list"),
                                ('[5]', "not strings"), ("[] " + "x" * 70000, "too large")):
            with self.subTest(reason=reason):
                path = self.directory / f"{reason}.json"
                path.write_text(content if isinstance(content, str) else content, encoding="utf-8")
                self.assertRaises(ValueError, relay.load_allowlist, path)

    def test_load_deduplicates_and_enforces_entry_cap(self):
        path = self.directory / "allowlist.json"
        path.write_text(json.dumps(["echo one", " echo one ", "echo two"]), encoding="utf-8")
        self.assertEqual(relay.load_allowlist(path), ["echo one", "echo two"])
        path.write_text(json.dumps([f"cmd{i}" for i in range(65)]), encoding="utf-8")
        self.assertRaises(ValueError, relay.load_allowlist, path)
        path.write_text(json.dumps([f"cmd{i}" for i in range(64)]), encoding="utf-8")
        self.assertEqual(len(relay.load_allowlist(path)), 64)

    def test_save_rejects_oversized_payload(self):
        path = self.directory / "allowlist.json"
        self.assertRaises(ValueError, relay.save_allowlist, path, ["x" * 5000] * 64)

    def test_seeding_creates_defaults_once_and_never_overwrites(self):
        path = self.directory / "home" / "allowlist.json"
        self.assertTrue(seed_default_allowlist(path))
        self.assertEqual(relay.load_allowlist(path), list(relay.DEFAULT_ALLOWLIST))
        relay.save_allowlist(path, ["custom only"])
        self.assertFalse(seed_default_allowlist(path))
        self.assertEqual(relay.load_allowlist(path), ["custom only"])
        path.unlink()
        self.assertTrue(seed_default_allowlist(path))
        self.assertEqual(relay.load_allowlist(path), list(relay.DEFAULT_ALLOWLIST))

    def test_default_entries_are_valid_and_effective(self):
        for entry in relay.DEFAULT_ALLOWLIST:
            with self.subTest(entry=entry):
                self.assertEqual(relay.validate_allowlist_entry(entry), entry)
        self.assertLessEqual(len(relay.DEFAULT_ALLOWLIST), relay.MAX_ALLOWLIST_ENTRIES)
        # Every default must actually grant its own auto-run in an active mode.
        for entry in relay.DEFAULT_ALLOWLIST:
            with self.subTest(match=entry):
                self.assertTrue(relay.allowlist_matches(list(relay.DEFAULT_ALLOWLIST), entry + " --extra"))


class DeskAllowlistTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.store = self.root / "allowlist.json"
        self.desk = DeskServer(Engine(self.root, {}), self.root, {}, allowlist_path=self.store)
        self.addCleanup(self.desk.server_close)

    def api(self, route, **body):
        return self.desk.dispatch("/api/" + route, body)

    def start(self):
        return self.api("bridge/start", kind="web")["id"]

    def send(self, bridge, message, tool, **args):
        return self.api("bridge/request", bridge=bridge, id=message, text=request(tool, **args))

    def add(self, entry):
        return self.api("allowlist/add", entry=entry)["allowlist"]

    def test_bridged_matching_command_auto_executes_in_read_mode(self):
        self.assertEqual(self.add("echo"), ["echo"])
        self.api("policy", mode="read")
        bridge = self.start()
        reply = self.send(bridge, "auto", "command", command="echo desk-allow")
        self.assertEqual(reply["state"], "done")
        result = json.loads(reply["reply"])["result"]
        self.assertEqual(result["exit_code"], 0)
        self.assertIn("desk-allow", result["output"])
        self.assertFalse(self.desk.pending)
        self.assertIsNone(self.desk.active_command)
        self.assertEqual(self.api("bridge/status", bridge=bridge)["last"]["outcome"], "executed")
        self.api("bridge/ack", bridge=bridge, id="auto")

    def test_manual_matching_command_auto_executes_in_write_mode(self):
        self.add("echo")
        self.api("policy", mode="write")
        reply = self.api("preview", text=request("command", command="echo desk-manual"))
        self.assertIn("result", reply)
        self.assertEqual(reply["result"]["exit_code"], 0)
        self.assertIn("desk-manual", reply["result"]["output"])
        self.assertFalse(self.desk.pending)
        self.assertIsNone(self.api("overview")["command"])

    def test_ask_mode_still_prompts_for_matching_command(self):
        self.add("echo")
        bridge = self.start()
        reply = self.send(bridge, "ask", "command", command="echo held-back")
        self.assertEqual(reply["state"], "pending")
        self.assertEqual(reply["preview"]["whitelistable"], False)
        self.assertEqual(reply["preview"]["command"], "echo held-back")
        self.api("cancel", id=reply["preview"]["id"])
        self.api("bridge/ack", bridge=bridge, id="ask")

    def test_guarded_and_unmatched_commands_prompt_with_flag(self):
        self.add("git status")
        self.api("policy", mode="all")
        bridge = self.start()
        for message, command, flag in (("spliced", "echo one; echo two", False),
                                       ("other", "printf plain", True)):
            with self.subTest(command=command):
                reply = self.send(bridge, message, "command", command=command)
                self.assertEqual(reply["state"], "pending")
                self.assertEqual(reply["preview"]["whitelistable"], flag)
                self.api("cancel", id=reply["preview"]["id"])
                self.api("bridge/ack", bridge=bridge, id=message)
        # A clean command matching the entry still skips the card entirely.
        self.api("policy", mode="read")
        done = self.send(bridge, "match", "command", command="git status --short")
        self.assertEqual(done["state"], "done")
        self.api("bridge/ack", bridge=bridge, id="match")

    def test_auto_command_registers_active_command_and_can_be_stopped(self):
        self.add("echo")
        self.api("policy", mode="read")
        bridge = self.start()
        started = threading.Event()

        def execute(plan, *, cancel_event):
            started.set()
            self.assertTrue(cancel_event.wait(4))
            return {"cancelled": True, "timed_out": False, "exit_code": None, "output": "before stop"}

        with patch.object(self.desk.engine, "execute", side_effect=execute), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.send, bridge, "blocked", "command", command="echo stuck")
            self.assertTrue(started.wait(3))
            key = self.api("overview")["command"]["id"]
            self.assertEqual(self.api("overview")["command"], {"id": key, "stopping": False})
            self.api("command/stop", id=key)
            reply = future.result(4)
        result = json.loads(reply["reply"])["result"]
        self.assertTrue(result["cancelled"])
        self.assertIsNone(self.api("overview")["command"])
        self.assertEqual(self.api("bridge/status", bridge=bridge)["last"]["outcome"], "interrupted")
        self.api("bridge/ack", bridge=bridge, id="blocked")

    def test_matching_command_falls_back_to_ticket_while_another_runs(self):
        self.add("echo")
        self.api("policy", mode="all")
        started = threading.Event()

        def execute(plan, *, cancel_event):
            started.set()
            self.assertTrue(cancel_event.wait(4))
            return {"cancelled": True, "timed_out": False, "exit_code": None, "output": ""}

        with patch.object(self.desk.engine, "execute", side_effect=execute), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.api, "preview", text=request("command", command="echo first"))
            self.assertTrue(started.wait(3))
            second = self.api("preview", text=request("command", command="echo second"))
            self.assertIn("id", second)
            self.assertEqual(second["tool"], "command")
            self.assertEqual(second["whitelistable"], True)
            key = self.api("overview")["command"]["id"]
            self.assertEqual(self.api("command/result", id=key), {"state": "running"})
            self.api("command/stop", id=key)
            done = future.result(4)
        self.assertEqual(self.api("command/result", id=key), {"state": "done", "result": done["result"]})
        self.assertTrue(self.api("cancel", id=second["id"])["result"]["cancelled"])

    def test_allowlist_routes_validate_and_persist(self):
        self.assertEqual(self.add("  echo  "), ["echo"])
        self.assertEqual(json.loads(self.store.read_text("utf-8")), ["echo"])
        self.assertEqual(self.add("echo"), ["echo"])
        self.assertEqual(self.add("git status"), ["echo", "git status"])
        self.assertEqual(self.api("allowlist/remove", entry="echo")["allowlist"], ["git status"])
        self.assertEqual(self.api("allowlist/remove", entry="echo")["allowlist"], ["git status"])
        self.assertEqual(json.loads(self.store.read_text("utf-8")), ["git status"])
        for bad in ("", "   ", "a;b", "a|b", "a`b", "$(x", "a\nb", 5):
            with self.subTest(bad=bad):
                with self.assertRaises(RequestError):
                    self.api("allowlist/add", entry=bad)
        for i in range(63):
            self.add(f"cmd{i}")
        with self.assertRaises(RequestError):
            self.add("overflow")
        self.assertEqual(len(json.loads(self.store.read_text("utf-8"))), 64)
        self.assertIn("allowlist", self.api("overview"))
        self.assertIn("allowlist", self.api("session"))

    def test_allowlist_survives_server_restart(self):
        self.add("echo")
        second = DeskServer(Engine(self.root, {}), self.root, {}, allowlist_path=self.store)
        self.addCleanup(second.server_close)
        second.dispatch("/api/policy", {"mode": "read"})
        reply = second.dispatch("/api/preview", {"text": request("command", command="echo reloaded")})
        self.assertIn("result", reply)
        self.assertEqual(reply["result"]["exit_code"], 0)

    def test_corrupt_allowlist_file_fails_construction(self):
        self.store.parent.mkdir(parents=True, exist_ok=True)
        self.store.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            DeskServer(Engine(self.root, {}), self.root, {}, allowlist_path=self.store)

    def test_default_construction_keeps_allowlist_in_memory(self):
        desk = DeskServer(Engine(self.root, {}), self.root, {})
        self.addCleanup(desk.server_close)
        home = Path.home() / ".gemini-local-desk" / "allowlist.json"
        before = home.read_bytes() if home.exists() else None
        self.addCleanup(lambda: home.write_bytes(before) if before is not None else home.unlink(missing_ok=True))
        desk.dispatch("/api/allowlist/add", {"entry": "echo"})
        self.assertEqual(desk.allowlist, ["echo"])
        self.assertEqual(home.exists(), before is not None)
        if before is not None:
            self.assertEqual(home.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
