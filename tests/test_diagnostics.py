import concurrent.futures
import json
import tracemalloc
import unittest
from unittest.mock import patch

from localdesk.diagnostics import Diagnostics, MAX_BROWSER_EVENTS, MAX_EVENTS


class DiagnosticsTests(unittest.TestCase):
    def test_ring_evicts_old_events_and_merges_repeats(self):
        timeline = Diagnostics()
        with patch("localdesk.diagnostics.time.monotonic", return_value=timeline.started + 1):
            for _ in range(10000):
                timeline.record("http", "request_failed", status=409, operation="bridge/status")
        report = timeline.report([], None)
        self.assertEqual([e["count"] for e in report["events"]], [1, 10000])
        with patch("localdesk.diagnostics.time.monotonic", return_value=timeline.started + 6.010):
            timeline.record("http", "request_failed", status=409, operation="bridge/status")
        self.assertEqual(timeline.report([], None)["events"][-1]["count"], 1)
        for i in range(MAX_EVENTS + 20):
            timeline.record("tool", "execution_error", tool="read" if i % 2 else "write", bridge="web")
        report = timeline.report([], None)
        self.assertEqual(len(report["events"]), MAX_EVENTS)
        self.assertEqual(report["evicted_events"], 23)
        self.assertEqual(report["events"][-1]["tool"], "read")

    def test_concurrent_flood_keeps_the_same_memory_ceiling(self):
        timeline = Diagnostics()

        def fill(count):
            for index in range(count):
                timeline.record("http", "request_failed", status=400 + index % 200, operation="bridge/request")

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(fill, [MAX_EVENTS] * 4))
        self.assertEqual(len(timeline.report([], None)["events"]), MAX_EVENTS)
        # After saturation only the fixed ring remains live, even with high-cardinality input.
        tracemalloc.start()
        try:
            fill(2000)
            baseline = tracemalloc.get_traced_memory()[0]
            fill(20000)
            self.assertLess(tracemalloc.get_traced_memory()[0] - baseline, 32 * 1024)
        finally:
            tracemalloc.stop()
        report = timeline.report([{"source": "workbench", "code": "page_opened"}] * MAX_BROWSER_EVENTS, {})
        self.assertLess(len(json.dumps(report).encode()), 64 * 1024)

    def test_client_and_internal_records_reject_or_omit_untrusted_fields(self):
        timeline = Diagnostics()
        self.assertFalse(timeline.record("extension", "secret text"))
        timeline.record("tool", "preview_error", tool="secret task name", operation="weird path", status="secret",
                        bridge="secret URL")
        event = timeline.report([], {})["events"][-1]
        self.assertEqual(event["tool"], "unknown")
        self.assertEqual(set(event), {"source", "code", "first_ms", "last_ms", "count", "tool"})
        base = {"source": "workbench", "code": "api_http_error"}
        for bad in ([base] * (MAX_BROWSER_EVENTS + 1), [None],
                    [{**base, "message": "private"}], [{**base, "operation": "secret url"}],
                    [{**base, "source": "extension"}], [{**base, "code": []}],
                    [{**base, "status": True}], [{**base, "age_ms": -1}]):
            with self.subTest(bad=bad[:1]), self.assertRaises(ValueError):
                timeline.report(bad, {})
