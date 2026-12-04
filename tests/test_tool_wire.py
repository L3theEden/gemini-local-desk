import json
from pathlib import Path
import unittest

from localdesk.protocol import (
    CommandFormatError, ToolFormatError, classify_bridge_message, command_fingerprint,
    parse_bridge_request, parse_request, result_command_fingerprints, result_tool_fingerprints,
    tool_fingerprint,
)


CASES = json.loads(Path(__file__).with_name("tool-wire-cases.json").read_text(encoding="utf-8"))
TOOLS = {"context", "list", "read", "read_many", "search", "find", "grep", "write", "edit",
         "mkdir", "run", "ask_user", "command"}


class ToolWireTests(unittest.TestCase):
    def test_shared_classification_and_diagnostics(self):
        self.assertEqual(len(CASES), len({case["name"] for case in CASES}))
        diagnosed_tools = set()
        for case in CASES:
            with self.subTest(name=case["name"]):
                text = case["text"]
                verdict = classify_bridge_message(text)
                self.assertEqual(verdict["kind"], case["kind"])
                json.dumps(verdict, ensure_ascii=False).encode("utf-8")
                if case["kind"] == "request":
                    self.assertEqual(parse_bridge_request(text), case["request"])
                elif case["kind"] == "answer":
                    with self.assertRaises(ValueError) as caught:
                        parse_bridge_request(text)
                    self.assertNotIsInstance(caught.exception, (ToolFormatError, CommandFormatError))
                else:
                    error_class = ToolFormatError if case["kind"] == "tool_error" else CommandFormatError
                    for parse in (parse_request, parse_bridge_request):
                        with self.assertRaises(error_class) as caught:
                            parse(text)
                        self.assertEqual(str(caught.exception), verdict["error"])
                    self.assertIn(case["contains"], verdict["error"])
                    if error_class == ToolFormatError:
                        self.assertTrue(verdict["error"].startswith("工具请求格式错误，尚未执行。"))
                        self.assertEqual(verdict["tool"], case["tool"])
                        self.assertEqual(caught.exception.tool, case["tool"])
                        example = parse_bridge_request(verdict["error"].split("格式示例：\n")[1].splitlines()[0])
                        self.assertIn("仅修正格式", verdict["error"])
                        if case["tool"] != "tool":
                            self.assertEqual(example["tool"], case["tool"])
                            diagnosed_tools.add(case["tool"])
                    else:
                        diagnosed_tools.add("command")
                        self.assertEqual(set(verdict), {"kind", "error"})
        self.assertEqual(diagnosed_tools, TOOLS)

    def test_dedicated_error_requires_standalone_message_even_in_manual_paste(self):
        source = '{"tool":"read","args":{"path":"src/file.txt",}}'
        for text in ("说明\n```json\n" + source + "\n```", "```json\n" + source + "\n```\n说明"):
            with self.subTest(text=text), self.assertRaises(ValueError) as caught:
                parse_request(text)
            self.assertNotIsInstance(caught.exception, ToolFormatError)
        self.assertEqual(parse_request(text.replace('txt",', 'txt"')), {"tool": "read", "args": {"path": "src/file.txt"}})

    def test_complete_message_fingerprints_ignore_framing_but_never_repair_invalid_data(self):
        malformed = '{"tool":"read","args":{"path":"a",}}'
        valid = '{"tool":"read","args":{"path":"a"}}'
        broken_key = tool_fingerprint(malformed)
        valid_key = tool_fingerprint(valid)
        self.assertIsNotNone(broken_key)
        self.assertIsNotNone(valid_key)
        self.assertNotEqual(broken_key, valid_key)
        self.assertEqual(broken_key, tool_fingerprint("```json\n" + malformed + "\n```"))
        self.assertEqual(valid_key, tool_fingerprint('{"args": { "path":"a" }, "tool":"read"}'))
        self.assertNotEqual(broken_key, tool_fingerprint(malformed.replace('"a"', '"b"')))
        self.assertNotEqual(valid_key, tool_fingerprint(valid.replace('"read"', '"list"')))
        self.assertIsNone(tool_fingerprint("示例：\n" + malformed))
        self.assertIsNone(tool_fingerprint(malformed[:-1]))
        self.assertIsNone(tool_fingerprint(json.dumps({"result": {"output": malformed}})))

    def test_read_and_process_results_match_only_complete_documented_bodies(self):
        read = '{"tool":"read","args":{"path":"a"}}'
        invalid = '{"tool":"write","args":[]}'
        keys = {tool_fingerprint(read), tool_fingerprint(invalid)}
        result = {"tool": "read_many", "files": [{"text": read}, {"text": invalid}, {"error":invalid}]}
        self.assertEqual(result_tool_fingerprints(result), keys)
        self.assertEqual(result_tool_fingerprints({"tool":"run","output": read, "stdout": invalid}), keys)
        for result in ({"tool":"list","text":read}, {"result":{"text":read}}, {"output":"\nExample:\n"+read},
                       {"tool":"read_many","files":[{"error":invalid}]}, {"tool":"read","stderr":invalid}):
            with self.subTest(result=result):
                self.assertEqual(result_tool_fingerprints(result), set())

    def test_command_compatibility_and_invalid_command_echo(self):
        v1 = "LOCALDESK_COMMAND_V1\n{}\necho ok  "
        old = '{"tool":"command","args":{"command":"echo ok  "}}'
        invalid = '{"tool":"command","args":{"command":"echo "example""}}'
        self.assertEqual(command_fingerprint(v1), command_fingerprint(old))
        self.assertEqual(tool_fingerprint(v1), tool_fingerprint(old))
        self.assertIsNone(command_fingerprint(invalid))
        self.assertIsNotNone(tool_fingerprint(invalid))
        self.assertEqual(result_command_fingerprints({"tool":"command","output":invalid}), set())
        self.assertEqual(result_tool_fingerprints({"tool":"command","output":invalid}), {tool_fingerprint(invalid)})

    def test_raw_surrogates_in_strings_and_keys_never_escape_in_errors(self):
        for text in ('{"tool":"read","args":{"path":"\ud800"}}',
                     '{"tool":"write","args":{"\ud800":"text"}}',
                     '{"tool":"command","args":{"command":"echo ok","cwd":"\ud800"}}',
                     'LOCALDESK_COMMAND_V1\n{"cwd":"\ud800"}\necho ok'):
            with self.subTest(text=ascii(text)):
                verdict = classify_bridge_message(text)
                self.assertIn(verdict["kind"], {"tool_error", "command_error"})
                self.assertIn("U+D800", verdict["error"])
                verdict["error"].encode("utf-8")
                self.assertIsNotNone(tool_fingerprint(text))
