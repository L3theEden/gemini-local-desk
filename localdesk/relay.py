"""One live chat, one outstanding turn. DeskServer owns synchronization."""

import hashlib
import json
import os
import secrets
import threading
from dataclasses import dataclass, field
from typing import Optional

from .chat import Chat, RequestError, request_bytes
from .engine import MAX_COMMAND, first_invisible_character
from .protocol import classify_bridge_message, decode, tool_fingerprint, result_tool_fingerprints


READ_TOOLS = frozenset({"context", "list", "search", "read"})
FILE_TOOLS = READ_TOOLS | {"mkdir", "edit", "write"}
POLICIES = {
    "ask": frozenset(),
    "read": READ_TOOLS,
    "write": FILE_TOOLS,
    "all": FILE_TOOLS | {"run"},
}

ALLOWLIST_MODES = frozenset({"read", "write", "all"})
MAX_ALLOWLIST_ENTRIES = 64
MAX_ALLOWLIST_BYTES = 64 * 1024
# Seeded into the user-level file on first launch. Read-only inspection
# commands only: no content readers (cat/head run as the system user outside
# the project sandbox) and no mutating subcommands (git branch -D et al.).
DEFAULT_ALLOWLIST = ("date", "echo", "git diff", "git log", "git show", "git status", "pwd")
# Shell control syntax shared by POSIX sh and cmd.exe. A command containing
# any of these can splice in a second statement and never auto-executes.
_GUARD_CHARACTERS = frozenset(";|&<>^%`")


def command_has_guard_symbols(text):
    """True when shell control syntax (sh and cmd.exe) can never auto-execute."""
    return any(char in _GUARD_CHARACTERS for char in text) or "$(" in text


def allowlist_blocked(command):
    return command_has_guard_symbols(command)


def allowlist_matches(entries, command):
    """Whitespace-token prefix match.

    Entry tokens must equal the command's leading tokens: entry "git status"
    matches "git status --short", not "git push" and not "git statusx".
    Guarded commands never match.
    """
    if allowlist_blocked(command):
        return False
    tokens = command.split()
    if not tokens:
        return False
    for entry in entries:
        wanted = entry.split()
        if wanted and len(wanted) <= len(tokens) and tokens[:len(wanted)] == wanted:
            return True
    return False


def validate_allowlist_entry(value):
    if not isinstance(value, str):
        raise ValueError("白名单条目必须是字符串。")
    char = first_invisible_character(value)
    if char is not None:
        raise ValueError(f"白名单条目含有控制字符、不可见格式字符或换行（U+{ord(char):04X}）。")
    value = value.strip()
    if not value or len(value.encode("utf-8")) > MAX_COMMAND:
        raise ValueError("白名单条目必须是 4 KiB 以内的非空单行命令。")
    if command_has_guard_symbols(value):
        raise ValueError("白名单条目不能包含 ; | & < > ^ % 反引号或 $( ，这类命令永远不会自动执行。")
    return value


def load_allowlist(path):
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return []
    if len(data) > MAX_ALLOWLIST_BYTES:
        raise ValueError("命令白名单文件超过 64 KiB。")
    entries = decode(data.decode("utf-8-sig"))
    if not isinstance(entries, list) or any(not isinstance(entry, str) for entry in entries):
        raise ValueError("命令白名单文件必须是字符串数组。")
    cleaned = []
    for entry in entries:
        entry = validate_allowlist_entry(entry)
        if entry not in cleaned:
            cleaned.append(entry)
    if len(cleaned) > MAX_ALLOWLIST_ENTRIES:
        raise ValueError(f"命令白名单最多 {MAX_ALLOWLIST_ENTRIES} 条。")
    return cleaned


def save_allowlist(path, entries):
    payload = (json.dumps(entries, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(payload) > MAX_ALLOWLIST_BYTES:
        raise ValueError("命令白名单超过 64 KiB。")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        fd = os.open(tmp, flags, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


@dataclass
class Turn:
    id: str
    fingerprint: bytes
    tool: str
    title: str
    preview: Optional[dict] = None
    reply: Optional[str] = None
    entry: Optional[dict] = None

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
    max_turns = 1024

    def _is_result_echo(self, text):
        return (bool(self.echoed_requests) and self.echo_turn == self.chat.sequence
                and tool_fingerprint(text) in self.echoed_requests)

    def consecutive_format_errors(self):
        return self.format_error_count if self.format_error_sequence == self.chat.sequence else 0

    def classify(self, text):
        if self._is_result_echo(text):
            return {"kind": "answer"}
        verdict = classify_bridge_message(text)
        if verdict["kind"] in ("command_error", "tool_error"):
            verdict["retry"] = self.consecutive_format_errors() < 2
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

    def status(self, mode):
        status = {"bridge": self.id, "kind": self.kind, "mode": mode,
                  "state": "stopped" if self.stopped else "idle"}
        if self.turn:
            status.update(self.turn.snapshot())
        if self.last:
            status["last"] = dict(self.last)
        status.update(question_id=self.chat.question_id, handshake=self.chat.handshake,
                      can_send=self.chat.phase(self) == "ready", chat_state=self.chat.phase(self))
        if self.chat.outbound:
            status["outbound"] = dict(self.chat.outbound)
        return status

    def ack(self, message_id):
        if not isinstance(message_id, str) or message_id not in self.seen:
            raise RequestError(409, "回执与已收到的消息不匹配。")
        if self.turn and self.turn.id == message_id:
            if self.turn.reply is None:
                raise RequestError(409, "工具请求还没有可回传的结果。")
            self.chat.ack_tool(self.turn.entry)
            # This guard applies only to the immediate model response after a
            # confirmed delivery. Appending a new user/assistant/tool row advances
            # the sequence. Retrying an earlier ACK cannot install a stale guard.
            self.echo_turn = self.chat.sequence
            result = json.loads(self.turn.reply)["result"]
            self.echoed_requests = result_tool_fingerprints(result, tool=self.turn.tool)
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
class Operation:
    state: object
    tool: str
    bridge: Optional[Bridge] = None
    cancel_event: Optional[threading.Event] = None


@dataclass
class Ticket:
    expires: float
    operation: Operation


@dataclass
class QuestionReceipt:
    expires: float
    bridge_id: Optional[str]
    result: dict
