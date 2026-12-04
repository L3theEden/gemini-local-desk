import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from localdesk import questions
from localdesk.engine import Engine
from localdesk.server import DeskServer, RequestError


class QuestionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.desk = DeskServer(Engine(root, {}), root, {})
        self.addCleanup(self.desk.server_close)
        self.items = [{"id": "主题", "question": "用哪个主题？", "options": ["浅色", "深色"]},
                      {"id": "extras", "question": "需要哪些导出格式？", "multiple": True,
                       "options": ["PNG", "PDF", "SVG"]}]
        self.answers = {"主题": {"selected": [], "text": "跟随系统"},
                        "extras": {"selected": ["SVG", "PDF"], "text": "PDF 用于打印。"}}

    def api(self, route, **body):
        return self.desk.dispatch("/api/" + route, body)

    def request(self):
        return json.dumps({"tool": "ask_user", "args": {"questions": self.items}}, ensure_ascii=False)

    def manual(self):
        return self.api("preview", text=self.request())

    def expect(self, status, route, **body):
        with self.assertRaises(RequestError) as err:
            self.api(route, **body)
        self.assertEqual(err.exception.status, status)

    def test_all_modes_and_sources_need_answers_and_execute_cannot_consume_them(self):
        self.assertIn("/questions.js", self.desk.assets)
        for mode in ("ask", "read", "write", "all"):
            with self.subTest(mode=mode):
                self.api("policy", mode=mode)
                preview = self.manual()
                self.assertEqual(preview["source"], "manual")
                self.assertIs(preview["questions"][0]["multiple"], False)
                self.assertIs(preview["questions"][1]["multiple"], True)
                self.expect(409, "execute", id=preview["id"])
                self.assertEqual(self.api("questions/pending", id=preview["id"]), {"preview": preview})
                self.api("cancel", id=preview["id"])
                bridge = self.api("bridge/start", kind="web", question="排版")["id"]
                request = dict(bridge=bridge, id="form", text=self.request())
                held = self.api("bridge/request", **request)
                self.assertEqual(held, self.api("bridge/request", **request))
                self.assertEqual(held["state"], "pending")
                ticket = held["preview"]["id"]
                self.assertEqual(held["preview"]["source"], "web")
                self.expect(409, "questions/pending", id=ticket)
                self.expect(409, "execute", id=ticket)
                self.assertEqual(self.api("chat/history")["state"], "approval")
                self.assertEqual(self.api("overview")["bridge"]["status"]["preview"], held["preview"])
                result = self.api("questions/submit", id=ticket, answers=self.answers)["result"]
                for item in self.items:
                    self.assertEqual(result["answers"][item["id"]],
                                     {"question": item["question"], **self.answers[item["id"]]})
                completed = self.api("bridge/request", **request)
                self.assertEqual(completed["state"], "done")
                self.assertEqual(json.loads(completed["reply"]), {"result": result})
                row = self.api("chat/history")["messages"][-1]
                self.assertNotIn("preview_id", row)
                self.assertEqual(json.loads(row["result"]), {"result": result})
                self.api("bridge/ack", bridge=bridge, id="form")
                self.expect(409, "bridge/request", **request)
                self.expect(409, "questions/pending", id=ticket)
                self.assertEqual(self.api("questions/submit", id=ticket, answers=self.answers)["result"], result)
                self.api("bridge/stop", bridge=bridge)
                self.expect(409, "questions/submit", id=ticket, answers=self.answers)

    def test_invalid_answers_keep_ticket_and_cannot_target_a_different_operation(self):
        ticket = self.manual()["id"]
        invalid = [None, {}, {"主题": self.answers["主题"]}, {**self.answers, "extra": self.answers["主题"]}]
        for choice in [["浅色", "深色"], ["其他"], [{}], "浅色", None]:
            invalid.append({**self.answers, "主题": {"selected": choice, "text": ""}})
        for entry in [{"text": "缺少 selected"}, {"selected": []}, {"selected": [], "text": " "},
                      {"selected": ["PDF", "PDF"], "text": ""}, {"selected": [], "text": "a" * 2001},
                      {"selected": ["PDF"], "text": "a\x00b"}, {"selected": [], "text": "\ud800"}]:
            invalid.append({**self.answers, "extras": entry})
        for answers in invalid:
            with self.subTest(answers=answers):
                self.expect(400, "questions/submit", id=ticket, answers=answers)
        self.assertEqual(self.api("questions/pending", id=ticket)["preview"]["id"], ticket)
        self.answers["主题"] = {"selected": ["深色"], "text": "仅夜间"}
        result = self.api("questions/submit", id=ticket, answers=self.answers)
        self.assertEqual(self.api("questions/submit", id=ticket, answers=self.answers), result)
        self.assertEqual(self.api("questions/pending", id=ticket), result)
        self.expect(409, "cancel", id=ticket)
        changed = {**self.answers, "主题": {"selected": ["浅色"], "text": ""}}
        self.expect(409, "questions/submit", id=ticket, answers=changed)
        ordinary = self.api("preview", text='{"tool":"list","args":{}}')["id"]
        self.expect(409, "questions/submit", id=ordinary, answers=self.answers)
        self.expect(409, "questions/pending", id=ordinary)
        self.assertIn("entries", self.api("execute", id=ordinary)["result"])

    def test_early_cancel_disconnect_and_bounded_manual_recovery(self):
        self.desk.max_question_receipts = 2
        first = self.manual()["id"]
        cancelled = self.api("cancel", id=first)
        self.assertTrue(cancelled["result"]["cancelled"])
        self.assertEqual(self.api("cancel", id=first), cancelled)
        self.assertEqual(self.api("questions/pending", id=first)["result"], cancelled["result"])
        self.expect(409, "questions/submit", id=first, answers=self.answers)
        bridge = self.api("bridge/start", kind="web")["id"]
        request = dict(bridge=bridge, id="question", text=self.request())
        held = self.api("bridge/request", **request)["preview"]["id"]
        result = self.api("cancel", id=held)["result"]
        self.assertTrue(result["cancelled"])
        self.assertEqual(json.loads(self.api("bridge/status", bridge=bridge)["reply"]), {"result": result})
        self.assertEqual(self.api("chat/history")["messages"][-1]["state"], "cancelled")
        self.api("bridge/ack", bridge=bridge, id="question")
        held = self.api("bridge/request", **{**request, "id": "unanswered"})["preview"]["id"]
        self.api("bridge/stop", bridge=bridge)
        self.expect(409, "questions/submit", id=held, answers=self.answers)
        self.expect(409, "cancel", id=held)
        self.assertEqual(self.api("chat/history")["messages"][-2]["state"], "stopped")
        for _ in range(2):
            self.api("cancel", id=self.manual()["id"])
        self.expect(409, "questions/pending", id=first)

    def test_question_expiry_is_longer_than_regular_ticket_and_invalidates_receipts(self):
        with patch("localdesk.server.time.monotonic", return_value=100):
            ticket = self.manual()["id"]
            closed = self.manual()["id"]
            self.api("cancel", id=closed)
            bridge = self.api("bridge/start", kind="web")["id"]
            turn = self.api("bridge/request", bridge=bridge, id="q", text=self.request())
        with patch("localdesk.server.time.monotonic", return_value=1899):
            self.assertIn("preview", self.api("questions/pending", id=ticket))
            self.assertIn("result", self.api("questions/pending", id=closed))
            self.assertEqual(self.api("bridge/status", bridge=bridge)["state"], "pending")
        with patch("localdesk.server.time.monotonic", return_value=1900):
            self.expect(409, "questions/pending", id=ticket)
            self.expect(409, "questions/pending", id=closed)
            self.expect(409, "questions/submit", id=turn["preview"]["id"], answers=self.answers)
            self.assertIn("过期", self.api("bridge/status", bridge=bridge)["reply"])
            self.assertEqual(self.api("chat/history")["messages"][-1]["state"], "expired")

    def test_concurrent_disagreeing_responses_record_one_outcome(self):
        bridge = self.api("bridge/start", kind="web")["id"]
        ticket = self.api("bridge/request", bridge=bridge, id="q", text=self.request())["preview"]["id"]
        bodies = [(f"answers-{i}", {"主题": {"selected": [], "text": str(i)}, "extras": self.answers["extras"]})
                  for i in range(5)]

        def decide(action):
            name, answers = action
            try:
                if name == "cancel":
                    return self.api("cancel", id=ticket)["result"]
                return self.api("questions/submit", id=ticket, answers=answers)["result"]
            except RequestError as err:
                self.assertEqual(err.status, 409)
                return None

        with ThreadPoolExecutor(6) as pool:
            outcomes = [v for v in pool.map(decide, bodies + [("cancel", None)]) if v is not None]
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(json.loads(self.api("bridge/status", bridge=bridge)["reply"])["result"], outcomes[0])
        self.assertEqual(len([r for r in self.api("chat/history")["messages"] if r["role"] == "tool"]), 1)

    def test_numeric_ids_preserve_original_order_in_mac_history_and_model_reply(self):
        self.items = [dict(self.items[0], id="30"), dict(self.items[1], id="5")]
        answers = {"5": self.answers["extras"], "30": self.answers["主题"]}
        self.desk.on_bridge_start = lambda *_: None
        with patch("sys.platform", "darwin"):
            bridge = self.api("bridge/start", kind="mac")["id"]
        held = self.api("bridge/request", bridge=bridge, id="ordered", text=self.request())
        self.assertEqual(held["preview"]["source"], "mac")
        # Waiting for answers leaves independent manual operations available.
        self.api("policy", mode="read")
        self.assertIn("result", self.api("preview", text='{"tool":"list","args":{}}'))
        self.expect(409, "bridge/request", bridge=bridge, id="next", text=self.request())
        submitted = self.api("questions/submit", id=held["preview"]["id"], answers=answers)
        self.assertEqual(submitted["result"]["question_ids"], ["30", "5"])
        self.assertEqual(json.loads(self.api("bridge/status", bridge=bridge)["reply"]), submitted)
        self.assertEqual(json.loads(self.api("chat/history")["messages"][-1]["result"]), submitted)

    def test_validates_question_schema_and_keeps_long_answers_in_history(self):
        first = self.items[0]
        invalid = [None, (), [], [first] * 5, [first, first], [{}], [dict(first, multiple=1)],
                   [dict(first, id="__proto__")], [dict(first, id="   ")], [dict(first, question="")],
                   [dict(first, options=["a"])], [dict(first, options=["a"] * 6)],
                   [dict(first, options=["a", " a "])], [dict(first, options=[{}, "ok"])],
                   [dict(first, options=["a\n", "b"])], [dict(first, extra=True)]]
        for items in invalid:
            with self.subTest(items=items), self.assertRaises(RequestError):
                questions.prepare({"questions": items})
        self.items = [dict(first, id=str(i)) for i in range(4)]
        answers = {str(i): {"selected": [], "text": "答" * 2000} for i in range(4)}
        bridge = self.api("bridge/start", kind="web")["id"]
        ticket = self.api("bridge/request", bridge=bridge, id="q", text=self.request())["preview"]["id"]
        result = self.api("questions/submit", id=ticket, answers=answers)
        row = self.api("chat/history")["messages"][-1]
        self.assertFalse(row["result_truncated"])
        self.assertEqual(json.loads(row["result"]), result)
