"""Bounded, structured troubleshooting events. Only fixed labels enter the recorder."""

import platform
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import NamedTuple, Optional

from . import __version__


MAX_EVENTS = 256
MAX_BROWSER_EVENTS = 48
MAX_DIAGNOSTICS_BODY = 16 * 1024
_SCRIPTS = ("app.js", "chat.js", "pairing.js", "questions.js")
OPERATIONS = frozenset({
    "session", "overview", "policy", "preview", "execute", "cancel", "chat/history", "chat/send",
    "exports/markdown", "exports/source", "questions/pending", "questions/submit", "command/stop",
    "command/result", "bridge/start", "bridge/resume", "bridge/status", "bridge/pair/begin",
    "bridge/pair/finish", "bridge/request", "bridge/classify", "bridge/answer", "bridge/activity",
    "bridge/delivered", "bridge/ack", "bridge/stop", "diagnostics/export", "diagnostics/event",
    "allowlist/add", "allowlist/remove", "git-auto", "git-policy", "trusted/discover",
    "workspaces", "workspace/switch", "sessions/history", "workspace/suggest", "handoff/preview",
    "handoff/prepare", "checkpoints", "checkpoints/undo", "checkpoints/undo_all",
})
_TOOLS = frozenset({"ask_user", "context", "list", "read", "search",
                    "mkdir", "edit", "write", "move", "remove", "undo", "command", "run", "tool_help", "batch"})
_ERROR_CATEGORIES = ((FileNotFoundError, "not_found"), (PermissionError, "permission_denied"),
                     (TimeoutError, "timeout"), (ValueError, "invalid_value"),
                     (OSError, "os_error"), (TypeError, "type_error"))
_CODES = {
    "server": frozenset({"started", "browser_open_failed", "bridge_started", "bridge_resumed", "bridge_paired",
                         "bridge_stopped", "bridge_failed"}),
    "http": frozenset({"request_failed", "internal_error", "completed"}),
    "tool": frozenset({"format_error", "preview_error", "approval_required", "expired", "cancelled",
                       "executed", "execution_error", "timed_out", "interrupted"}),
    "mac": frozenset({"connected", "paired", "resumed", "disconnected", "connect_failed", "accessibility_denied",
                      "app_unavailable", "window_unavailable", "window_changed", "composer_unavailable", "send_failed",
                      "send_started", "send_delivered", "send_receipt_timeout", "send_receipt_mismatch",
                      "chat_receipt_unavailable", "turn_changed", "approval_invalidated", "approval_timeout",
                      "draft_blocked", "reply_delayed", "reply_read_failed", "reply_received", "transport_failed"}),
    "extension": frozenset({"web_started", "web_start_failed", "web_editor_unavailable", "web_modal_waiting",
                            "web_modal_timeout", "web_draft_blocked", "web_send_failed", "web_receipt_timeout",
                            "web_response_error", "web_response_timeout", "web_response_unrecognized",
                            "web_turn_changed", "web_route_changed", "web_offline", "web_workbench_unavailable",
                            "web_tab_closed", "web_tab_reloaded", "web_stopped", "web_observer_failed"}),
    "workbench": frozenset({"page_opened", "javascript_error", "unhandled_rejection", "local_unreachable",
                            "local_recovered", "api_network_error", "api_http_error", "api_invalid_response",
                            "extension_unavailable", "extension_ready", "report_export_failed"}),
}


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _number(value, low, high):
    return type(value) is int and low <= value <= high


class _Event(NamedTuple):
    source: str
    code: str
    first_ms: int
    last_ms: int
    count: int
    status: Optional[int]
    operation: Optional[str]
    tool: Optional[str]
    duration_ms: Optional[int]
    bridge: Optional[str]
    category: Optional[str]


class Diagnostics:
    def __init__(self):
        self.started = time.monotonic()
        self.environment = {"version": __version__, "platform": sys.platform,
                            "python": platform.python_version(), "started_at": _utc_now()}
        self.events = deque(maxlen=MAX_EVENTS)
        self.lock = threading.Lock()
        self.evicted = 0
        self.record("server", "started")

    def record(self, source, code, *, status=None, operation=None, tool=None, duration_ms=None, bridge=None, error=None):
        if not isinstance(source, str) or not isinstance(code, str) or code not in _CODES.get(source, ()):
            return False
        if not _number(status, 100, 599):
            status = None
        if not isinstance(operation, str) or operation not in OPERATIONS:
            operation = None
        if tool is not None and (not isinstance(tool, str) or tool not in _TOOLS):
            tool = "unknown"
        if not _number(duration_ms, 0, 3_600_000):
            duration_ms = None
        if bridge not in ("web", "mac", "manual"):
            bridge = None
        category = None
        if error is not None:
            category = next((label for kind, label in _ERROR_CATEGORIES if isinstance(error, kind)), "unexpected")
        with self.lock:
            now = int((time.monotonic() - self.started) * 1000)
            event = _Event(source, code, now, now, 1, status, operation, tool, duration_ms, bridge, category)
            if self.events:
                previous = self.events[-1]
                if (event[:2] == previous[:2] and event[5:] == previous[5:]
                        and now - previous.first_ms <= 5000):
                    self.events[-1] = previous._replace(last_ms=now, count=min(previous.count + 1, 2**31 - 1))
                    return True
            if len(self.events) == MAX_EVENTS:
                self.evicted = min(self.evicted + 1, 2**31 - 1)
            self.events.append(event)
        return True

    def report(self, browser_events, summary):
        if not isinstance(browser_events, list) or len(browser_events) > MAX_BROWSER_EVENTS:
            raise ValueError("浏览器诊断记录超过限制或格式无效。")
        clean = []
        for entry in browser_events:
            if (not isinstance(entry, dict)
                    or set(entry) - {"source", "code", "status", "age_ms", "operation", "script", "line", "column"}
                    or entry.get("source") != "workbench" or not isinstance(entry.get("code"), str)
                    or entry["code"] not in _CODES["workbench"]
                    or ("status" in entry and not _number(entry["status"], 100, 599))
                    or ("age_ms" in entry and not _number(entry["age_ms"], 0, 86_400_000))
                    or ("operation" in entry and
                        (not isinstance(entry["operation"], str) or entry["operation"] not in OPERATIONS))):
                raise ValueError("浏览器诊断记录包含未知字段或事件。")
            if ("script" in entry and (entry["code"] != "javascript_error" or entry["script"] not in _SCRIPTS)
                    or "line" in entry and ("script" not in entry or not _number(entry["line"], 1, 200_000))
                    or "column" in entry and ("line" not in entry or not _number(entry["column"], 0, 200_000))):
                raise ValueError("浏览器脚本位置无效。")
            clean.append(dict(entry))
        with self.lock:
            events, evicted = tuple(self.events), self.evicted
        return {"schema_version": 1, "scope": "session", "exported_at": _utc_now(),
                "workbench": dict(self.environment), "summary": summary,
                "limits": {"server_events": MAX_EVENTS, "browser_events": MAX_BROWSER_EVENTS},
                "evicted_events": evicted,
                "events": [{key: value for key, value in event._asdict().items() if value is not None}
                           for event in events],
                "browser_events": clean}
