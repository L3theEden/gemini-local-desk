import json
import sys
import tempfile
from pathlib import Path
import unittest

from localdesk.engine import Engine
from localdesk.protocol import (
    CommandFormatError, ToolFormatError, classify_bridge_message, command_fingerprint,
    instructions, pairing_instructions, parse_bridge_request, parse_request,
    result_command_fingerprints, result_tool_fingerprints, tool_fingerprint, tool_help,
)
from localdesk.questions import prepare as prepare_questions
from localdesk.relay import Bridge


CASES = json.loads(Path(__file__).with_name("tool-wire-cases.json").read_text(encoding="utf-8"))
TOOLS = {"context", "list", "read", "search", "write", "edit", "mkdir", "run", "ask_user", "command", "tool_help"}


class ToolWireTests(unittest.TestCase):
    def test_connection_guides_list_canonical_arguments_by_tool_availability(self):
        question = "核对正文"
        task_names = ["verify"]
        startup = instructions(task_names, question=question)
        pair = pairing_instructions(task_names, "GLD-SAMPLE")
        manual = instructions(task_names, manual=True)
        expected = {
            "context": ("{}",), "list": ("{path?,limit?,offset?}", "entries"),
            "search": ("{mode?,query?,glob?,path?,case_sensitive?,limit?,offset?}", "mode=glob 必填 glob，省略 query"),
            "read": ("{path,start?,limit?}", "{path,offset_bytes,limit_bytes?,version?}", "{files:[...]}", "result.files"),
            "edit": ("{path,edits:[{old_text,new_text},...]}",), "write": ("{path,content}",),
             "tool_help": ("{tool?}",), "command": ("{command,cwd?,timeout_seconds?}",),
        }
        self.assertEqual(set(expected), {"context", "list", "search", "read", "edit", "write", "command", "tool_help"})
        for text in (startup, pair, manual):
            self.assertLess(len(text), 1200)
            self.assertIn("常用工具", text)
            self.assertIn("按需工具", text)
            for name, snippets in expected.items():
                line, = [row for row in text.splitlines() if row.startswith(name + " ")]
                for snippet in snippets:
                    self.assertIn(snippet, line)
            for old in ("find", "grep", "read_many"):
                self.assertFalse(any(row.startswith(old + " ") for row in text.splitlines()))
            self.assertIn('"tool":"command","args":{"command":"git status --short"}', text)
            self.assertIn('"tool":"tool_help","args":', text)
            self.assertNotIn("LOCALDESK_COMMAND_V1", text)
            self.assertNotIn("mkdir", text)
            self.assertNotIn("\nrun ", text)
            self.assertIn("用 && 串联步骤，前一步成功才继续", text)
            self.assertNotIn("result.results", text)
            self.assertNotIn("{path,old_text,new_text}", text)
            self.assertNotIn("next_offset_bytes", text)
        for text in (startup, pair):
            self.assertIn("顶层 results", text)
        self.assertIn("手动传递请逐条发送", manual)
        self.assertNotIn("批量数组含", manual)
        self.assertNotIn("\nrun ", instructions([]))
        read_usage = tool_help({"tool": "read"}, [])["usage"]
        self.assertIn("next_offset_bytes 非空时用作 offset_bytes", read_usage)
        self.assertIn("next_start 非空时用作 start", read_usage)
        self.assertTrue(startup.endswith(question))
        self.assertTrue(pair.endswith("\nGLD-SAMPLE"))

    def test_batch_repair_requires_a_standalone_tool_reply(self):
        malformed = '[{"tool":"read","args":{"path":"README.md"}},]'
        for text in (malformed, f"```json\n{malformed}\n```"):
            with self.subTest(text=text):
                self.assertEqual(classify_bridge_message(text)["tool"], "batch")
        for text in ("[]", '[{"result":{"tool":"read"}}]', '["example"]', f"示例：\n{malformed}"):
            with self.subTest(text=text):
                self.assertEqual(classify_bridge_message(text), {"kind": "answer"})

    def test_help_examples_and_batched_read_use_the_same_tool_name(self):
        names = {entry["name"] for entry in tool_help({}, [])["tools"]}
        self.assertNotIn("run", names)
        self.assertFalse({"find", "grep", "read_many"} & names)
        self.assertNotIn("mkdir", names)
        for removed in ("run", "mkdir"):
            with self.assertRaises(ValueError):
                tool_help({"tool": removed}, ["unit-test"])
        command_help = tool_help({"tool": "command"}, [])
        array = command_help["batch_example"]
        self.assertEqual(parse_bridge_request(json.dumps(array))["items"], tuple(array))
        self.assertIn("命令字符串须按 JSON 转义", command_help["usage"])
        self.assertEqual(command_help["example"]["tool"], "command")
        self.assertNotIn("LOCALDESK_COMMAND_V1", command_help["usage"])
        batch = '{"tool":"read","args":{"files":["README.md"]}}'
        self.assertEqual(parse_bridge_request(batch), {"tool": "read", "args": {"files": ["README.md"]}})
        for removed in ("find", "grep", "read_many"):
            with self.subTest(tool=removed), self.assertRaisesRegex(ValueError, "已知工具"):
                tool_help({"tool": removed}, [])
        self.assertEqual(classify_bridge_message('{"tool":"tool_help","args":[]}')["kind"], "tool_error")

    def test_every_tool_example_passes_runtime_validation_and_rejects_extra_fields(self):
        tasks = {"check": [sys.executable, "-c", "pass"]}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, text in (("README.md", "# sample\n"), ("build.log", "status\n"), ("notes.txt", "原文\n")):
                (root / name).write_text(text, encoding="utf-8")
            engine = Engine(root, tasks)

            def validate(request):
                name, args = request["tool"], request["args"]
                if name == "ask_user":
                    return prepare_questions(args)
                if name == "tool_help":
                    return tool_help(args, tasks)
                return engine.preview(request)

            for entry in tool_help({}, tasks)["tools"]:
                name = entry["name"]
                with self.subTest(tool=name):
                    detail = tool_help({"tool": name}, tasks)
                    for example in (detail["example"], *detail.get("examples", [])):
                        raw = example if isinstance(example, str) else json.dumps(example)
                        request = parse_bridge_request(raw)
                        self.assertEqual(parse_request(raw), request)
                        validate(request)
                        invalid = {"tool": name, "args": {**request["args"], "unexpected": True}}
                        with self.assertRaises(ValueError):
                            validate(invalid)
                    if "batch_example" in detail:
                        for request in parse_bridge_request(json.dumps(detail["batch_example"]))["items"]:
                            validate(request)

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
        result = {"tool": "read", "files": [{"text": read}, {"text": invalid}, {"error":invalid}]}
        self.assertEqual(result_tool_fingerprints(result), keys)
        self.assertEqual(result_tool_fingerprints({"files": result["files"]}), keys)
        self.assertEqual(result_tool_fingerprints({"tool":"run","output": read, "stdout": invalid}), keys)
        for result in ({"tool":"list","text":read}, {"result":{"text":read}}, {"output":"\nExample:\n"+read},
                       {"tool":"read","files":[{"error":invalid}]}, {"tool":"read","stderr":invalid}):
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

    def test_complete_duplicate_command_echo_is_answer_even_when_rendered_as_code(self):
        frame = 'LOCALDESK_COMMAND_V1\n{}\ngit show --format="%h %s" HEAD  '
        raw = frame + "\r\n\r\n" + frame
        fenced = "\n\n".join("```text\n" + part + "\n```" for part in (frame, frame))
        self.assertIsNone(command_fingerprint(raw))
        self.assertIsNotNone(tool_fingerprint(raw))
        self.assertEqual(tool_fingerprint(raw), tool_fingerprint(fenced))
        bridge = Bridge("mac")
        self.assertEqual(bridge.classify(fenced)["kind"], "command_error")
        bridge.echoed_requests = result_tool_fingerprints({"tool": "read", "text": raw})
        bridge.echo_turn = bridge.chat.sequence
        self.assertEqual(bridge.classify(fenced), {"kind": "answer"})

        prose = "这是工具格式示例。\n" + raw
        self.assertEqual(classify_bridge_message(prose), {"kind": "answer"})
        self.assertIsNone(tool_fingerprint(prose))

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
