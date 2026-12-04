import json
import unittest
from pathlib import Path

from localdesk.protocol import (
    COMMAND_GUIDE, COMMAND_MARKER, CommandFormatError, classify_bridge_message,
    command_fingerprint, instructions, parse_bridge_request, parse_request, result_command_fingerprints,
)


class CommandWireTests(unittest.TestCase):
    def test_shared_command_messages(self):
        cases = json.loads(Path(__file__).with_name("command-wire-cases.json").read_text(encoding="utf-8"))
        self.assertEqual(len({case["name"] for case in cases}), len(cases))
        for case in cases:
            for parse in (parse_request, parse_bridge_request):
                with self.subTest(name=case["name"], parser=parse.__name__):
                    text = case["text"]
                    if case["kind"] == "request":
                        self.assertEqual(parse(text), case["request"])
                        self.assertEqual(classify_bridge_message(text), {"kind": "request"})
                    elif case["kind"] == "error":
                        with self.assertRaises(CommandFormatError) as raised:
                            parse(text)
                        message = str(raised.exception)
                        self.assertIn("命令格式错误，尚未执行", message)
                        self.assertIn(case["contains"], message)
                        self.assertIn(COMMAND_MARKER + "\n{}\ngit status --short", message)
                        self.assertEqual(classify_bridge_message(text), {"kind": "command_error", "error": message})
                    else:
                        self.assertEqual(case["kind"], "ordinary")
                        with self.assertRaises(ValueError) as raised:
                            parse(text)
                        self.assertNotIsInstance(raised.exception, CommandFormatError)
                        self.assertEqual(classify_bridge_message(text), {"kind": "answer"})

    def test_command_bytes_and_literal_control_characters(self):
        prefix = COMMAND_MARKER + "\n{}\n"
        for char in ("\x01", "\u202e", "\u2028", "\ud800"):
            with self.subTest(code=ord(char)), self.assertRaisesRegex(CommandFormatError, f"U\\+{ord(char):04X}"):
                parse_bridge_request(prefix + "echo a" + char + "b")
        fitting = "é" * 2048
        self.assertEqual(parse_request(prefix + fitting)["args"]["command"], fitting)
        with self.assertRaisesRegex(CommandFormatError, "4 KiB"):
            parse_request(prefix + fitting + "é")

    def test_standalone_legacy_messages_and_existing_manual_noncommand_paste(self):
        example = '说明\n```json\n{"tool":"list","args":{"path":"."}}\n```'
        self.assertEqual(parse_request(example), {"tool": "list", "args": {"path": "."}})
        self.assertEqual(classify_bridge_message(example), {"kind": "answer"})
        source = r'{"tool":"command","args":{"command":"echo \u12ZZ"}}'
        with self.assertRaisesRegex(CommandFormatError, r"\\u"):
            parse_bridge_request(source)
        self.assertEqual(classify_bridge_message(source + "\n" + source), {"kind": "answer"})
        self.assertEqual(classify_bridge_message('{"example":' + source + '}'), {"kind": "answer"})

    def test_first_and_follow_up_guidance_show_the_exact_wire_format(self):
        self.assertIn(COMMAND_MARKER + "\n{}\ngit status --short", COMMAND_GUIDE)
        self.assertIn(COMMAND_GUIDE, instructions([]))
        self.assertIn("默认逐条审批", instructions([]))

    def test_native_and_server_use_the_same_result_echo_identity(self):
        message = COMMAND_MARKER + '\n{"cwd":"."}\necho x  '
        key = command_fingerprint(message)
        self.assertIsNotNone(key)
        shell = {"tool": "command", "args": {"command": "echo x  ", "cwd": "."}}
        self.assertEqual(command_fingerprint(json.dumps(shell)), key)
        for result in ({"output": message}, {"stdout": message}, {"path": "notes", "text": message},
                       {"files": [{"text": message}, {"error": "other file"}]}):
            self.assertEqual(result_command_fingerprints(result), {key})
        for result in ({"result": {"output": message}}, {"text": "example\n" + message}, {"matches": [{"text": message}]}):
            self.assertEqual(result_command_fingerprints(result), set())
        self.assertEqual(result_command_fingerprints({"text": message}, tool="list"), set())
