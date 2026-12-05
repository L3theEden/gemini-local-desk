import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from localdesk.engine import Engine
from localdesk.protocol import command_fingerprint, instructions, parse_bridge_request, parse_request, tool_help
from localdesk.server import DeskServer
from localdesk import protocol


class ProtocolV2Tests(unittest.TestCase):
    def test_json_is_default_and_bootstrap_meets_reduction_budget(self):
        # v1.12.0 instructions([], no project data) was 1317 characters.
        guide = instructions([])
        self.assertLessEqual(len(guide), int(1317 * .85))
        with patch.object(protocol, "COMMAND_GUIDE", protocol.COMMAND_GUIDE.replace("POSIX /bin/sh", "Windows cmd.exe")):
            self.assertLessEqual(len(instructions([])), int(1317 * .85))
        self.assertNotIn("LOCALDESK_COMMAND_V1", guide)
        self.assertNotIn("mkdir", guide)
        self.assertNotIn("\nrun ", guide)
        self.assertEqual(tool_help({"tool": "command"}, [])["example"]["tool"], "command")
        names = {row["name"] for row in tool_help({}, ["legacy-task"])["tools"]}
        self.assertFalse({"mkdir", "run"} & names)

    def test_command_forms_share_preview_and_default_fingerprint(self):
        text = 'git status --short && git diff --stat'
        payload = {"tool": "command", "args": {"command": text}}
        explicit = {"tool": "command", "args": {"command": text, "cwd": ".", "timeout_seconds": 30}}
        frame = 'LOCALDESK_COMMAND_V1\n{}\n' + text
        with tempfile.TemporaryDirectory() as directory:
            engine = Engine(Path(directory))
            previews = []
            for source in (json.dumps(payload), json.dumps(explicit), frame):
                self.assertEqual(parse_request(source), parse_bridge_request(source))
                public, plan = engine.preview(parse_request(source))
                previews.append(public)
                self.assertEqual(plan.content, text)
                self.assertEqual(command_fingerprint(source), command_fingerprint(frame))
            self.assertEqual(previews[0], previews[1])
            self.assertEqual(previews[1], previews[2])
            batch = parse_bridge_request(json.dumps([payload, {"tool": "list", "args": {}}]))
            self.assertEqual(engine.preview(batch["items"][0])[0], previews[0])

    def test_second_command_format_failure_offers_raw_fallback_once(self):
        with tempfile.TemporaryDirectory() as directory:
            desk = DeskServer(Engine(Path(directory)), Path(directory))
            self.addCleanup(desk.server_close)
            opening = desk.dispatch("/api/bridge/start", {"kind": "web", "question": "检查状态"})
            bridge = opening["id"]
            malformed = '{"tool":"command","args":{"command":"echo "broken""}}'
            for index in (1, 2):
                verdict = desk.dispatch("/api/bridge/classify", {"bridge": bridge, "text": malformed})
                self.assertTrue(verdict["retry"])
                self.assertEqual("LOCALDESK_COMMAND_V1" in verdict["error"], index == 2)
                response = desk.dispatch("/api/bridge/request", {"bridge": bridge, "id": str(index), "text": malformed})
                receipt = json.loads(response["reply"])["result"]
                self.assertFalse(receipt["executed"])
                self.assertEqual(receipt["error"], verdict["error"])
                desk.dispatch("/api/bridge/ack", {"bridge": bridge, "id": str(index)})
            self.assertFalse(desk.dispatch("/api/bridge/classify", {"bridge": bridge, "text": malformed})["retry"])
            self.assertFalse(desk.pending)
