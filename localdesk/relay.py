"""One live chat, one outstanding turn. DeskServer owns synchronization."""

import hashlib
import json
import secrets
import threading
from dataclasses import dataclass, field
from typing import Optional

from .chat import Chat, RequestError, request_bytes
from .protocol import classify_bridge_message, tool_fingerprint, result_tool_fingerprints


READ_TOOLS = frozenset({"context", "list", "search", "read"})
FILE_TOOLS = READ_TOOLS | {"mkdir", "edit", "write", "move"}
POLICIES = {
    "ask": frozenset(),
    "read": READ_TOOLS,
    "write": FILE_TOOLS,
    "all": FILE_TOOLS | {"remove"},
}

@dataclass
class Turn:
    id: str
    fingerprint: bytes
    tool: str
    title: str
    preview: Optional[dict] = None
    reply: Optional[str] = None
    entry: Optional[dict] = None
    # Batch turns keep one chat row and one result per item; the turn reply
    # is assembled only after every item reaches a terminal state.
    items: Optional[tuple] = None
    entries: Optional[list] = None
    results: Optional[list] = None
    cursor: int = 0

    @property
    def batch(self):
        return self.items is not None

    def snapshot(self):
        if self.reply is not None:
            return {"state": "done", "id": self.id, "reply": self.reply}
        if self.preview is not None:
            return {"state": "pending", "id": self.id, "preview": dict(self.preview)}
        return {"state": "pending", "id": self.id, "running": True}


@dataclass
class Bridge:
    kind: str
    id: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    stopped: bool = False
    turn: Optional[Turn] = None
    seen: set = field(default_factory=set)
    last: Optional[dict] = None
    chat: Chat = field(default_factory=Chat)
    resumed_from: Optional[str] = None
    pairing_id: Optional[str] = None
    echo_turn: Optional[int] = None
    echoed_requests: set = field(default_factory=set)
    format_error_count: int = 0
    format_error_sequence: Optional[int] = None
    format_error_tool: Optional[str] = None
    max_turns = 1024

    def _is_result_echo(self, text):
        return (bool(self.echoed_requests) and self.echo_turn == self.chat.sequence
                and tool_fingerprint(text) in self.echoed_requests)

    def consecutive_format_errors(self):
        return self.format_error_count if self.format_error_sequence == self.chat.sequence else 0

    def classify(self, text):
        if self._is_result_echo(text):
            return {"kind": "answer"}
        errors = self.consecutive_format_errors()
        fallback = errors >= 1 and self.format_error_tool == "command"
        verdict = classify_bridge_message(text, fallback_command_v1=fallback)
        if verdict["kind"] in ("command_error", "tool_error"):
            verdict["retry"] = errors < 2
        return verdict

    def start_turn(self, message_id, text):
        if not isinstance(message_id, str) or not 1 <= len(message_id) <= 256:
            raise RequestError(400, "模型回复需要有效的消息 ID。")
        fingerprint = hashlib.sha256(request_bytes(text)).digest()
        if self.turn and self.turn.id == message_id:
            if self.turn.fingerprint != fingerprint:
                raise RequestError(409, "同一消息 ID 的请求内容已改变。")
            return self.turn.snapshot(), fingerprint
        if message_id in self.seen:
            raise RequestError(409, "这个请求已完成回传。")
        if message_id in self.chat.answers or message_id in self.chat.sent:
            raise RequestError(409, "这个消息 ID 已用于聊天。")
        if self.turn:
            raise RequestError(409, "上一个工具请求尚未完成回传。")
        if self.chat.outbound:
            raise RequestError(409, "本机问题尚未发出。")
        if self._is_result_echo(text):
            raise RequestError(409, "这条消息回显了上一个工具的结果，请作为普通回答登记。")
        if len(self.seen) >= self.max_turns:
            # Never evict identifiers from a live bridge: replays must stay inert.
            raise RequestError(429, "本次桥接已达到消息上限，请停止后重新连接。")
        return None, fingerprint

    def finish(self, result, outcome):
        turn = self.turn
        turn.preview = None
        turn.reply = json.dumps({"result": result}, ensure_ascii=False)
        self.last = {"tool": turn.tool[:64], "title": turn.title[:240], "outcome": outcome}
        self.chat.finish_tool(turn.entry, outcome, turn.title, result, turn.reply)

    def finish_batch_item(self, index, title, result, outcome):
        # One item reached a terminal state: record its row and result. The
        # turn itself stays open until every item has a result.
        turn = self.turn
        turn.results[index] = result
        reply = json.dumps({"result": result}, ensure_ascii=False)
        self.chat.finish_tool(turn.entries[index], outcome, title, result, reply)

    def finish_batch(self, outcome):
        turn = self.turn
        turn.preview = None
        turn.reply = json.dumps({"results": [{"result": result} for result in turn.results]},
                                ensure_ascii=False)
        self.last = {"tool": "batch", "title": turn.title[:240], "outcome": outcome}

    def status(self, mode):
        status = {"bridge": self.id, "kind": self.kind, "mode": mode,
                  "state": "stopped" if self.stopped else "idle"}
        if self.turn:
            status.update(self.turn.snapshot())
        if self.last:
            status["last"] = dict(self.last)
        status.update(question_id=self.chat.question_id, handshake=self.chat.handshake,
                      can_send=self.chat.phase(self) == "ready", chat_state=self.chat.phase(self),
                      context_pressure=self.chat.context_estimate())
        if self.chat.outbound:
            status["outbound"] = dict(self.chat.outbound)
        return status

    def ack(self, message_id):
        if not isinstance(message_id, str) or message_id not in self.seen:
            raise RequestError(409, "回执与已收到的消息不匹配。")
        if self.turn and self.turn.id == message_id:
            if self.turn.reply is None:
                raise RequestError(409, "工具请求还没有可回传的结果。")
            payload = json.loads(self.turn.reply)
            if self.turn.batch:
                for row in self.turn.entries:
                    self.chat.ack_tool(row)
                self.echoed_requests = result_tool_fingerprints(payload)
            else:
                self.chat.ack_tool(self.turn.entry)
                self.echoed_requests = result_tool_fingerprints(payload.get("result"), tool=self.turn.tool)
            # This guard applies only to the immediate model response after a
            # confirmed delivery. Appending a new user/assistant/tool row advances
            # the sequence. Retrying an earlier ACK cannot install a stale guard.
            self.echo_turn = self.chat.sequence
            self.turn = None
        return {"ok": True}


@dataclass
class MacPairing:
    id: str
    previous_id: Optional[str]
    prompt: str
    reply: str
    expires: float


@dataclass
class GitGrant:
    program: tuple
    level: str = "write"


@dataclass
class Operation:
    state: object
    tool: str
    bridge: Optional[Bridge] = None
    cancel_event: Optional[threading.Event] = None
    bound_command: Optional[object] = None
    legacy_argv: Optional[tuple] = None
    authorization: Optional[str] = None
    git_grant: Optional[GitGrant] = None
    remember_revision: Optional[int] = None
    remember_rules: Optional[list] = None
    # A batch item belongs to a live batch turn and resolves into that turn
    # instead of finishing it.
    batch_turn: Optional[Turn] = None
    batch_index: int = -1
    engine: Optional[object] = None
    undo_remaining: Optional[tuple] = None
    started_at: float = 0.0
    live_output: str = ""
    live_truncated: bool = False


@dataclass
class Ticket:
    expires: float
    operation: Operation


@dataclass
class QuestionReceipt:
    expires: float
    bridge_id: Optional[str]
    result: dict
