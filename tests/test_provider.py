"""Provider contract: capability advertising and response shaping."""

import threading
import unittest

from localdesk.provider import (FINISH_REASONS, Provider, ProviderCapabilities, StreamEvent, TurnRequest,
                                TurnResponse, TurnUsage, desk_capabilities, to_turn_response)


class ProviderContractTests(unittest.TestCase):
    def test_capabilities_describe_both_desk_channels(self):
        mac = desk_capabilities("mac")
        web = desk_capabilities("web")
        self.assertEqual((mac.kind, mac.channel), ("chat-to-token", "mac-ax"))
        self.assertEqual((web.kind, web.channel), ("chat-to-token", "browser-ext"))
        for caps in (mac, web):
            self.assertTrue(caps.prefer_batch_tools and caps.deferred_tools_only and caps.supports_rollover)
            self.assertFalse(caps.native_token_stream)
        self.assertRaises(ValueError, desk_capabilities, "carrier-pigeon")

    def test_turn_response_validates_enums_and_carries_usage(self):
        usage = TurnUsage(prompt_tokens=120, completion_tokens=8, total_tokens=128)
        reply = TurnResponse(content="ok", usage=usage)
        self.assertEqual((reply.finish_reason, reply.usage.estimated), ("stop", True))
        for bad in ({"finish_reason": "exploded"}, {"context_pressure": "crushing"}):
            with self.subTest(bad=bad):
                self.assertRaises(ValueError, TurnResponse, **bad)
        self.assertEqual(set(FINISH_REASONS), {"stop", "tool_calls", "blocked", "uncertain"})

    def test_requests_can_carry_an_abort_channel(self):
        event = threading.Event()
        request = TurnRequest(session_id="s", idempotency_key="k", messages=({"role": "user", "content": "hi"},),
                              abort_event=event)
        self.assertFalse(request.abort_event.is_set())
        request.abort_event.set()
        self.assertTrue(request.abort_event.is_set())

    def test_stream_events_are_honest_phases(self):
        events = tuple(StreamEvent(phase=phase) for phase in ("preflight", "generating", "settling"))
        self.assertEqual([event.phase for event in events], ["preflight", "generating", "settling"])

    def test_snapshot_adapter_shapes_bridge_turns(self):
        pending = to_turn_response({"state": "pending", "preview": {"id": "t"}})
        self.assertEqual(pending.finish_reason, "blocked")
        self.assertIsNone(pending.content)
        done = to_turn_response({"state": "done", "reply": '{"result": {"text": "结论"}}'}, context_pressure="high")
        self.assertEqual((done.content, done.finish_reason, done.context_pressure), ("结论", "stop", "high"))
        self.assertRaises(ValueError, to_turn_response, {"unexpected": True})

    def test_base_provider_is_an_explicit_contract(self):
        provider = Provider()
        self.assertRaises(NotImplementedError, provider.capabilities)
        request = TurnRequest(session_id="s", idempotency_key="k", messages=())
        self.assertRaises(NotImplementedError, provider.turn, request)
        self.assertRaises(NotImplementedError, provider.abort, "s")


if __name__ == "__main__":
    unittest.main()
