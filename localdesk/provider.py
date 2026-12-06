"""Model provider contract shared by the harness loop and every transport.

This is the corrected Phase-1 draft from the v3.0 next-gen definition: the
original sketch lacked an abort channel, streaming phase events and usage
fields. All three are first-class here so later phases do not have to break
implementations that already adopted the contract.
"""

import threading
from dataclasses import dataclass, field
from typing import Any, Optional, Tuple


FINISH_REASONS = ("stop", "tool_calls", "blocked", "uncertain")
PRESSURE_LEVELS = ("low", "medium", "high")
STREAM_PHASES = ("preflight", "generating", "settling", "streaming", "waiting_user")


@dataclass(frozen=True)
class ProviderCapabilities:
    kind: str                        # "chat-to-token" | "native-api"
    channel: str                     # "mac-ax" | "browser-ext" | "openai" | "anthropic" | "gemini"
    prefer_batch_tools: bool         # True -> guide 2-8 item batches and read.files
    deferred_tools_only: bool        # True -> skills/MCP must load on demand
    native_token_stream: bool        # False -> show honest phases, never a fake typewriter
    supports_rollover: bool          # True -> context pressure can roll over to a new chat


@dataclass(frozen=True)
class TurnRequest:
    session_id: str
    idempotency_key: str
    messages: Tuple[dict, ...]
    tools: Tuple[dict, ...] = ()
    batch_mode: str = "preferred"    # "preferred" | "allowed" | "off"
    # The abort channel the original draft lacked: providers must stop asking
    # the bound chat to generate once this is set and report finish_reason
    # "blocked" for the in-flight turn.
    abort_event: Optional[threading.Event] = field(default=None, compare=False)


@dataclass(frozen=True)
class StreamEvent:
    """Honest progress between dispatch and a settled reply; never tokens."""

    phase: str                       # one of STREAM_PHASES
    elapsed_ms: Optional[int] = None


@dataclass(frozen=True)
class TurnUsage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    estimated: bool = True           # Bridged chats can only estimate usage.


@dataclass(frozen=True)
class TurnResponse:
    content: Optional[str] = None
    tool_calls: Tuple[dict, ...] = ()
    finish_reason: str = "stop"      # one of FINISH_REASONS
    context_pressure: str = "low"    # one of PRESSURE_LEVELS
    repair_count: int = 0
    embedded_tool_candidate: Optional[str] = None
    error_code: Optional[str] = None
    usage: Optional[TurnUsage] = None
    stream_events: Tuple[StreamEvent, ...] = ()

    def __post_init__(self):
        if self.finish_reason not in FINISH_REASONS:
            raise ValueError(f"finish_reason 必须是 {FINISH_REASONS} 之一。")
        if self.context_pressure not in PRESSURE_LEVELS:
            raise ValueError(f"context_pressure 必须是 {PRESSURE_LEVELS} 之一。")


class Provider:
    """Minimal transport contract; the harness loop owns approvals and tools."""

    def capabilities(self):
        raise NotImplementedError

    def turn(self, request):
        """Run one turn; return (stream_events, TurnResponse)."""
        raise NotImplementedError

    def abort(self, session_id):
        """Best-effort cancellation of the in-flight turn for a session."""
        raise NotImplementedError


def desk_capabilities(kind):
    """Capabilities of the in-process bridge provider built from v2.x parts."""
    if kind not in ("mac", "web"):
        raise ValueError("未知的工作台通道。")
    return ProviderCapabilities(
        kind="chat-to-token",
        channel="mac-ax" if kind == "mac" else "browser-ext",
        prefer_batch_tools=True,
        deferred_tools_only=True,
        native_token_stream=False,   # Phase events only; no per-token stream.
        supports_rollover=True,
    )


def to_turn_response(snapshot, context_pressure="low", repair_count=0):
    """Adapt one bridge turn snapshot into the provider response shape."""
    if not isinstance(snapshot, dict) or "state" not in snapshot:
        raise ValueError("快照必须来自一次桥接轮次。")
    if snapshot.get("state") == "pending":
        return TurnResponse(finish_reason="blocked", context_pressure=context_pressure)
    reply = snapshot.get("reply")
    content = None
    if isinstance(reply, str):
        try:
            import json
            payload = json.loads(reply)
            content = payload.get("result", {}).get("text") if isinstance(payload, dict) else None
        except ValueError:
            content = reply
    return TurnResponse(content=content, context_pressure=context_pressure,
                        repair_count=repair_count)
