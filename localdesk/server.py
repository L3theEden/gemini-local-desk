"""Authenticated loopback HTTP API. One-time tickets bind execution to a preview."""

import hmac
import json
import secrets
import sys
import threading
import time
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files

from . import __version__, questions
from .allowlist import Allowlist, same_binding, validate_alias
from .diagnostics import Diagnostics, MAX_DIAGNOSTICS_BODY, OPERATIONS
from .engine import legacy_task_command, validate_command_text
from .git_command import GIT_POLICY_LEVELS
from .protocol import decode, instructions, pairing_instructions, parse_bridge_request, parse_request, tool_help
from .relay import Bridge, GitGrant, MacPairing, Operation, POLICIES, QuestionReceipt, RequestError, Ticket, Turn
from .routes import API_OPTIONAL, API_SHAPES, FEATURE_SHAPES
from . import attachments
from .workbench import WorkbenchFeatures


MAX_AUTO_COMMAND_SECONDS = 30
MAX_BATCH_REPLY_BYTES = 32 * 1024

_ITEM_TITLES = {"tool_help": "查看工具说明", "context": "读取项目概览"}


def _item_title(item):
    tool = item["tool"]
    if tool == "read":
        path = item["args"].get("path")
        if isinstance(path, str) and path:
            return f"读取文件 · {path[:240]}"
        return "批量读取文件" if "files" in item["args"] else "读取文件"
    return _ITEM_TITLES.get(tool, tool)


def _compact_batch_result(result):
    """Drop bulk fields first so a compacted item keeps its navigation metadata."""
    compacted = dict(result)
    compacted["batch_truncated"] = True
    files = compacted.get("files")
    if isinstance(files, list):
        compacted["file_count"] = len(files)
        compacted["files"] = [{key: value for key, value in item.items() if key != "text"}
                              if isinstance(item, dict) else item for item in files]
    if isinstance(compacted.get("text"), str):
        compacted["text"] = compacted["text"][:1024]
    if isinstance(compacted.get("output"), str) and len(compacted["output"]) > 1024:
        compacted["output"] = compacted["output"][-1024:]
        compacted["output_truncated"] = True
    for field, count in (("entries", "entry_count"), ("matches", "match_count")):
        values = compacted.get(field)
        if isinstance(values, list):
            compacted[count] = len(values)
            del compacted[field]
    return compacted


def _batch_receipt(result):
    """Keep the execution status even when the batch has no room for output."""
    keys = ("tool", "executed", "code", "exit_code", "timed_out", "cancelled", "authorization",
            "allowlist_saved")
    receipt = {key: result[key] for key in keys if key in result}
    receipt["batch_truncated"] = True
    if result.get("output") or result.get("output_truncated"):
        receipt["output_truncated"] = True
    if "error" in result:
        receipt["error"] = "该项发生错误，详情见工作台。"
    return receipt


def _batch_item_size(result):
    return len(json.dumps({"result": result}, ensure_ascii=False).encode("utf-8"))


class DeskServer(WorkbenchFeatures, ThreadingHTTPServer):
    # Join worker threads after signalling the active temporary command to stop.
    daemon_threads = False
    # A browser opens static assets, its icon and API connections together.
    # The stdlib's five pending connections can reset that initial burst.
    request_queue_size = 32
    ttl = 300
    question_ttl = 30 * 60
    pairing_ttl = 600
    max_question_receipts = 32
    max_pending = 12

    def __init__(self, engine, root, tasks=None, port=0, allowlist_path=None, state_dir=None):
        tasks = tasks or {}
        self.engine = engine
        self.diagnostics = Diagnostics()
        self.token = secrets.token_urlsafe(32)
        self._launch_code = None
        self._launch_expires = 0.0
        self.session_info = {"workspace": str(root), "tasks": sorted(tasks),
                             "version": __version__, "prompt": instructions(tasks, manual=True)}
        self.pending = {}
        self.question_receipts = {}
        self.mode = "ask"
        self.git_grant = None
        self.allowlist = Allowlist(allowlist_path)
        self.allowlist_revision = 0
        self.legacy_tasks = self._build_legacy_tasks(tasks)
        self.bridge = None
        self.manual_bridge = None
        self.bridge_error = None
        self.on_bridge_start = None
        self.on_bridge_stop = None
        self.on_bridge_can_resume = None
        self.on_bridge_resume = None
        self.on_bridge_pair = None
        self.on_bridge_verify = None
        self.on_bridge_withdraw = None
        self.pairing = None
        self.work_lock = threading.Lock()
        self.execution_lock = threading.Lock()
        self.lifecycle_lock = threading.RLock()
        self._event_cond = threading.Condition()
        self._event_seq = 0
        self._sse_clients = 0
        self._max_sse_clients = 16
        self.active_command = None
        self.last_manual_command = None
        self.closing = False
        self._init_workspace_features(state_dir)
        static = files("localdesk").joinpath("static")
        self.assets = {}
        for route, name, mime in (("/", "index.html", "text/html"),
                                  ("/app.js", "app.js", "text/javascript"),
                                  ("/chat.js", "chat.js", "text/javascript"),
                                  ("/pairing.js", "pairing.js", "text/javascript"),
                                  ("/questions.js", "questions.js", "text/javascript"),
                                  ("/stream.js", "stream.js", "text/javascript"),
                                  ("/brand.png", "brand.png", "image/png"),
                                  ("/style.css", "style.css", "text/css")):
            self.assets[route] = (static.joinpath(name).read_bytes(), mime if mime == "image/png" else mime + "; charset=utf-8")
        super().__init__(("127.0.0.1", port), DeskHandler)
        self.authority = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.authority

    def launch_url(self, ttl=30.0):
        """Return a short-lived single-use redirect URL so browser launch args omit the bearer token."""
        with self.work_lock:
            self._launch_code = secrets.token_urlsafe(18)
            self._launch_expires = time.monotonic() + ttl
            return f"{self.origin}/?launch={self._launch_code}"

    def consume_launch(self, code):
        with self.work_lock:
            expected, expires = self._launch_code, self._launch_expires
            if not expected or time.monotonic() > expires:
                self._launch_code = None
                return False
            if not isinstance(code, str) or not code.isascii() or not hmac.compare_digest(code, expected):
                return False
            self._launch_code = None
            return True

    _READ_ONLY_ROUTES = frozenset({
        "/api/session", "/api/overview", "/api/chat/history", "/api/bridge/status",
        "/api/bridge/classify", "/api/trusted/discover", "/api/workspaces",
        "/api/sessions/history", "/api/workspace/suggest", "/api/workspace/complete",
        "/api/checkpoints", "/api/handoff/preview", "/api/questions/pending",
        "/api/command/result", "/api/exports/source", "/api/diagnostics/export",
    })

    def _notify_event(self):
        with self._event_cond:
            self._event_seq += 1
            self._event_cond.notify_all()

    def dispatch(self, route, body):
        try:
            return self._dispatch_route(route, body)
        finally:
            if route not in self._READ_ONLY_ROUTES:
                self._notify_event()

    def _dispatch_route(self, route, body):
        if route in ("/api/diagnostics/export", "/api/diagnostics/event"):
            return self._diagnostics_request(route, body)
        if route not in API_SHAPES:
            raise RequestError(404, "未知接口。")
        optional = API_OPTIONAL.get(route, set())
        if not isinstance(body, dict) or set(body) - optional != API_SHAPES[route]:
            raise RequestError(400, "请求字段不正确。")
        if route in FEATURE_SHAPES:
            return self._dispatch_feature(route, body)
        if route == "/api/bridge/start":
            return self._start_bridge(body["kind"], body.get("question", ""), refs=body.get("refs", []))
        if route == "/api/bridge/resume":
            return self._resume_bridge(body["bridge"])
        if route == "/api/bridge/pair/begin":
            return self._begin_mac_pairing(body.get("replace"))
        if route == "/api/bridge/pair/finish":
            return self._finish_mac_pairing(body["id"])
        if route == "/api/bridge/stop":
            reason = body.get("reason")
            if reason is not None and (not isinstance(reason, str) or len(reason) > 2000):
                raise RequestError(400, "连接中断原因应为 2000 字以内的文本。")
            return self._stop_bridge(body["bridge"], reason)
        if route == "/api/execute":
            remember = body.get("remember", False)
            if type(remember) is not bool:
                raise RequestError(400, "remember 必须是布尔值。")
            return self._approve(body["id"], remember=remember)
        if route == "/api/trusted/discover":
            with self.work_lock:
                engine = self.engine
            return {"discovered_commands": engine.discover_commands()}
        with self.work_lock:
            self._expire_tickets()
            if route == "/api/chat/history":
                if body and (set(body) != {"bridge", "after"} or type(body["after"]) is not int):
                    raise RequestError(400, "历史版本需要 bridge 和整数 after。")
                if not self.bridge:
                    return {"bridge": None, "state": "error" if self.bridge_error else "disconnected",
                            "can_send": False, "revision": 0, "messages": [], "draft": "",
                            "truncated": False, "error": self.bridge_error}
                if (body and body["bridge"] == self.bridge.id
                        and body["after"] == self.bridge.chat.revision):
                    return {"unchanged": True, "revision": body["after"]}
                return self.bridge.chat.history(self.bridge)
            if route in ("/api/session", "/api/overview"):
                live = self.bridge if self.bridge and not self.bridge.stopped else None
                meta = {"id": live.id, "kind": live.kind} if live else None
                command = None
                if self.active_command:
                    key, op = self.active_command
                    command = {"id": key, "stopping": op.cancel_event.is_set()}
                    if op.authorization:
                        command["authorization"] = op.authorization
                    elapsed_ms = max(0, int((time.monotonic() - op.started_at) * 1000)) if op.started_at > 0 else 0
                    if op.live_output:
                        command["output"] = op.live_output[-8192:]
                        command["output_truncated"] = op.live_truncated or len(op.live_output) > 8192
                        command["elapsed_ms"] = elapsed_ms
                    elif elapsed_ms >= 500:
                        command["elapsed_ms"] = elapsed_ms
                git_policy = self.git_grant.level if self.git_grant else "off"
                overview = {"mode": self.mode, "git_auto": self.git_grant is not None, "git_policy": git_policy,
                            "pending_reverts": len(self.reverted_files),
                            **self._allowlist_overview(self.allowlist.entries()), "bridge": meta,
                            "resumable_mac": {"id": self.bridge.id} if self._can_resume(self.bridge) else None,
                            "command": command,
                            "mac_available": self._mac_available(), "bridge_error": self.bridge_error,
                            "manual_batch": self._manual_batch_status()}
                if route == "/api/session":
                    return {**self.session_info, **overview}
                if live:
                    meta["status"] = live.status(self.mode)
                    meta["status"].pop("reply", None)
                    meta["status"].pop("outbound", None)
                return overview
            if route == "/api/policy":
                mode = body["mode"]
                if not isinstance(mode, str) or mode not in POLICIES:
                    raise RequestError(400, "未知审批模式。")
                if mode != self.mode:
                    self.mode = mode
                    self.allowlist_revision += 1
                    if self.workspace_store:
                        self.workspace_store.open_workspace(self.engine.root, mode=mode)
                return {"mode": mode}
            if route == "/api/git-auto":
                return self._set_git_auto(body["enabled"])
            if route == "/api/git-policy":
                return self._set_git_policy(body["level"])
            if route in ("/api/allowlist/add", "/api/allowlist/remove"):
                return self._mutate_allowlist(
                    body["entry"],
                    body.get("cwd", "."),
                    adding=route == "/api/allowlist/add",
                    alias=body.get("alias", ""),
                    source=body.get("source", "user"),
                )
            if route == "/api/command/stop":
                if not self.active_command or body["id"] != self.active_command[0]:
                    raise RequestError(409, "这次命令已结束或已更换。")
                self.active_command[1].cancel_event.set()
                return {"ok": True}
            if route == "/api/command/result":
                if self.active_command and body["id"] == self.active_command[0] and not self.active_command[1].bridge:
                    return {"state": "running"}
                if self.last_manual_command and body["id"] == self.last_manual_command[0]:
                    return {"state": "done", "result": self.last_manual_command[1]}
                raise RequestError(409, "本机没有这次手动命令的结果。")
            if route == "/api/questions/pending":
                return self._manual_question(body["id"])
            if route == "/api/questions/submit":
                return self._answer_questions(body["id"], body["answers"])
            if route == "/api/exports/source":
                bridge = self._match(body["bridge"], allow_stopped=True)
                return {"text": bridge.chat.export_text(body["id"])}
            if route == "/api/exports/markdown":
                bridge = self._match(body["bridge"], allow_stopped=True)
                path = body["path"]
                if not isinstance(path, str) or not path.lower().endswith(".md"):
                    raise RequestError(400, "请使用项目内以 .md 结尾的文件名。")
                content = bridge.chat.export_text(body["id"])
                response = self._prepare({"tool": "write", "args": {"path": path, "content": content}},
                                         always_review=True)
            elif route == "/api/preview":
                always_review = body.get("always_review", False)
                if type(always_review) is not bool:
                    raise RequestError(400, "always_review 必须是布尔值。")
                request = parse_request(body["text"])
                if request["tool"] == "tool_help":
                    return {"result": self._tool_help(request["args"])}
                if request["tool"] == "batch":
                    response = self._prepare_manual_batch(request, always_review=always_review)
                else:
                    if self.manual_bridge and self.manual_bridge.turn and self.manual_bridge.turn.reply is None:
                        raise RequestError(409, "请先完成当前手动批量请求。")
                    response = self._prepare(request, always_review=always_review)
            elif route == "/api/cancel":
                key = body["id"]
                ticket = self.pending.get(key) if isinstance(key, str) else None
                response = self._consume(key, True, user_feedback=body.get("user_feedback"))
            else:
                bridge = self._match(body["bridge"], allow_stopped=route == "/api/bridge/status")
                if route == "/api/bridge/status":
                    return bridge.status(self.mode)
                if route == "/api/bridge/ack":
                    return bridge.ack(body["id"])
                if route == "/api/chat/send":
                    return self._send_user_message(bridge, body)
                if route == "/api/bridge/delivered":
                    return bridge.chat.delivered(body["id"])
                if route == "/api/bridge/classify":
                    return bridge.classify(body["text"])
                if route == "/api/bridge/answer":
                    flags = [body.get(key, False) for key in ("command_candidate", "tool_candidate")]
                    if any(type(flag) is not bool for flag in flags):
                        raise RequestError(400, "工具候选标记必须是布尔值。")
                    verdict = bridge.classify(body["text"]) if any(flags) else None
                    diagnostic = verdict if verdict and "error" in verdict else None
                    if diagnostic:
                        self.diagnostics.record("tool", "format_error", tool=diagnostic.get("tool", "command"),
                                                bridge=bridge.kind)
                    return bridge.chat.answer(bridge, body["id"], body["text"], diagnostic=diagnostic)
                if route == "/api/bridge/activity":
                    return bridge.chat.set_activity(body["state"], body.get("id"), body.get("text"), bridge)
                response = self._accept(bridge, body["id"], body["text"])
        if route == "/api/cancel" and self.on_bridge_withdraw and ticket:
            bridge = ticket.operation.bridge
            if bridge and bridge.kind == "mac":
                self.on_bridge_withdraw(bridge.id, key)
        if isinstance(response, Operation):
            return self._perform(response, reply_to_transport=route == "/api/bridge/request")
        return response

    def _diagnostics_request(self, route, body):
        if not isinstance(body, dict):
            raise RequestError(400, "诊断请求格式无效。")
        if route == "/api/diagnostics/event":
            if set(body) != {"code"} or not self.diagnostics.record("extension", body["code"]):
                raise RequestError(400, "未知诊断事件。")
            return {"ok": True}
        if set(body) - {"events"}:
            raise RequestError(400, "诊断导出请求格式无效。")
        # Preview and file I/O may hold work_lock. Export recent events anyway.
        summary = None
        if self.work_lock.acquire(blocking=False):
            try:
                bridge = self.bridge
                state = bridge.chat.phase(bridge) if bridge else "error" if self.bridge_error else "disconnected"
                summary = {"bridge": bridge.kind if bridge else None,
                           "state": state,
                           "mode": self.mode, "git_auto": self.git_grant is not None,
                           "pending_approvals": len(self.pending),
                           "command_running": self.active_command is not None}
            finally:
                self.work_lock.release()
        return self.diagnostics.report(body.get("events", []), summary)

    def _mac_available(self):
        return sys.platform == "darwin" and self.on_bridge_start is not None

    def _can_resume(self, bridge):
        return (bridge is not None and bridge.kind == "mac" and bridge.stopped
                and self.on_bridge_resume is not None and self.on_bridge_can_resume is not None
                and self.on_bridge_can_resume(bridge.id))

    def _begin_mac_pairing(self, replace=None):
        if replace is not None and (not isinstance(replace, str) or not 1 <= len(replace) <= 128):
            raise RequestError(400, "要更换的配对请求无效。")
        with self.lifecycle_lock:
            with self.work_lock:
                if not self._mac_available() or not self.on_bridge_pair:
                    raise RequestError(400, "当前工作台无法连接 Gemini Mac App。")
                if self.bridge and not self.bridge.stopped:
                    raise RequestError(409, "已有聊天连接，请先断开再配对。")
                previous_id = self.bridge.id if self.bridge else None
                now = time.monotonic()
                pair = self.pairing
                if not pair or pair.previous_id != previous_id or pair.expires <= now or replace == pair.id:
                    reply = "GLD-" + secrets.token_hex(12).upper()
                    context = None
                    if "context" in POLICIES[self.mode]:
                        _, plan = self.engine.preview({"tool": "context", "args": {}})
                        context = self.engine.execute(plan)
                    prompt = pairing_instructions(self.session_info["tasks"], reply, context=context,
                                                  handoff=self.handoff_pending["summary"] if self.handoff_pending else None)
                    pair = MacPairing(secrets.token_urlsafe(24), previous_id, prompt, reply, now + self.pairing_ttl)
                    self.pairing = pair
                return {"id": pair.id, "prompt": pair.prompt, "expires_in": max(1, int(pair.expires - now))}

    def _finish_mac_pairing(self, key):
        if not isinstance(key, str) or not 1 <= len(key) <= 128:
            raise RequestError(400, "配对请求无效。")
        with self.lifecycle_lock:
            with self.work_lock:
                old = self.bridge
                if old and not old.stopped:
                    if old.pairing_id == key:
                        return {"id": old.id, "kind": old.kind}
                    raise RequestError(409, "已有其他聊天连接。")
                pair = self.pairing
                if not pair or pair.id != key or pair.expires <= time.monotonic():
                    raise RequestError(410, "配对码已失效，请重新获取。")
                if pair.previous_id != (old.id if old else None):
                    raise RequestError(409, "工作台连接已更换，请重新配对。")
                new = Bridge("mac", pairing_id=key)
                if old and old.kind == "mac" and not self.handoff_pending:
                    new.chat = old.chat
            try:
                self.on_bridge_pair(new.id, pair.prompt, pair.reply)
            except Exception as exc:
                raise RequestError(409, str(exc) or "请确认原聊天已回复配对码，再重试。") from exc
            with self.work_lock:
                if new.chat is not getattr(old, "chat", None):
                    package = self.handoff_pending
                    self._bind_journal(new, parent_id=package["parent_id"] if package else None)
                    if package:
                        goals = package.get("context", {}).get("user_goals", [])
                        new.chat.first_goal = goals[0] if goals else None
                        new.chat._append("system", "已续接上一场项目会话。" + ("下一步：" + package["context"]["next_goal"] if package["context"].get("next_goal") else ""))
                    self.handoff_pending = None
                    self._archive_chat(old)
                    self.send_cache.clear()
                new.chat.resume("已与所选 Gemini App 聊天配对。从下一条新消息开始同步。此前的本地记录保留在上方。")
                self.bridge = new
                self.bridge_error = None
                self.pairing = None
            self.diagnostics.record("server", "bridge_paired", bridge="mac")
            return {"id": new.id, "kind": new.kind}

    def _resume_bridge(self, key):
        # The worker waits for lifecycle_lock before polling. Keep ordinary
        # history, approvals and other HTTP requests available during AX checks.
        with self.lifecycle_lock:
            with self.work_lock:
                old = self.bridge
                if old and not old.stopped and old.resumed_from is not None and old.resumed_from == key:
                    return {"id": old.id, "kind": old.kind}
                if old is None or old.id != key or not self._can_resume(old):
                    raise RequestError(409, "当前工作台没有可接回的 Mac 原聊天。")
                new = Bridge("mac", chat=old.chat, resumed_from=old.id)
            try:
                self.on_bridge_resume(old.id, new.id)
            except Exception as exc:
                raise RequestError(409, str(exc) or "未能核对原聊天，请回到 Gemini App 后重试。") from exc
            with self.work_lock:
                new.chat.resume()
                self.bridge = new
                self.bridge_error = None
                self.pairing = None
            self.diagnostics.record("server", "bridge_resumed", bridge="mac")
            return {"id": new.id, "kind": new.kind}

    def _match(self, key, allow_stopped=False):
        bridge = self.bridge
        if not bridge or key != bridge.id or (bridge.stopped and not allow_stopped):
            raise RequestError(409, "桥接已停止或会话已更换。")
        return bridge

    def _start_bridge(self, kind, question, *, refs=None):
        if (not isinstance(question, str) or len(question) > 2000 or "\x00" in question
                or any(0xD800 <= ord(c) <= 0xDFFF for c in question)):
            raise RequestError(400, "第一个问题应为 2000 字以内的文本。")
        if not question.strip():
            question = ""
        attachments.validate_mentions(question)
        with self.lifecycle_lock:
            with self.work_lock:
                if kind not in ("web", "mac"):
                    raise RequestError(400, "未知的聊天接入方式。")
                if self.bridge and not self.bridge.stopped:
                    raise RequestError(409, "当前已有聊天连接，请先停止。")
                if kind == "mac" and not self._mac_available():
                    self.bridge_error = "当前工作台不支持连接 macOS 桌面 App。"
                    raise RequestError(400, self.bridge_error)
                previous = self.bridge
                data = attachments.prepare(self.engine, [] if refs is None else refs)
                wire_question = attachments.compose(question, refs_data=data, reverted_files=self.reverted_files)
                handoff_package = self.handoff_pending
                if handoff_package:
                    wire_question = handoff_package["summary"] + ("\n\n【用户请求】\n" + wire_question if wire_question else "")
                bridge = self.bridge = Bridge(kind)
                self._bind_journal(bridge, parent_id=handoff_package["parent_id"] if handoff_package else None)
                bridge.chat.start(question)
                if handoff_package:
                    goals = handoff_package.get("context", {}).get("user_goals", [])
                    if goals and not bridge.chat.first_goal:
                        bridge.chat.first_goal = goals[0]
                    bridge.chat._append("system", "已续接上一场项目会话。" + ("下一步：" + handoff_package["context"]["next_goal"] if handoff_package["context"].get("next_goal") else ""))
                opening = {"question_id": bridge.chat.question_id, "handshake": bridge.chat.handshake}
                self.bridge_error = None
                include_context = "context" in POLICIES[self.mode]
            try:
                context = None
                if include_context:
                    _, plan = self.engine.preview({"tool": "context", "args": {}})
                    context = self.engine.execute(plan)
                prompt = instructions(self.session_info["tasks"], context=context, question=wire_question)
                if self.on_bridge_start:
                    self.on_bridge_start(kind, bridge.id, prompt)
                    if kind == "mac":
                        # The Mac adapter returns after verifying the sent user bubble.
                        with self.work_lock:
                            if not bridge.stopped:
                                bridge.chat.delivered(opening["question_id"])
            except Exception as exc:
                reason = str(exc) or "无法启动聊天连接。"
                self.fail_bridge(bridge.id, reason)
                with self.work_lock:
                    self._archive_chat(bridge)
                    if self._can_resume(previous):
                        self.bridge = previous
                        self.journal = getattr(previous.chat, "journal", None)
                raise RequestError(400, reason) from exc
            with self.work_lock:
                self._archive_chat(previous)
                self.send_cache.clear()
                self.reverted_files.clear()
                if self.handoff_pending is handoff_package:
                    self.handoff_pending = None
                self.pairing = None
            self.diagnostics.record("server", "bridge_started", bridge=kind)
            return {"id": bridge.id, "kind": kind, "prompt": prompt, **opening}

    def _stop_bridge(self, key, reason=None):
        with self.lifecycle_lock:
            with self.work_lock:
                bridge = self._match(key, allow_stopped=True)
                if bridge.stopped:
                    return {"ok": True, **bridge.status(self.mode)}
                if reason:
                    reason = str(reason)[:2000]
                if self.active_command and self.active_command[1].bridge is bridge:
                    self.active_command[1].cancel_event.set()
                bridge.chat.stop(reason, bridge.turn)
                bridge.stopped = True
                bridge.turn = None
                bridge.seen.clear()
                self.pending = {key: ticket for key, ticket in self.pending.items()
                                if ticket.operation.bridge is not bridge}
                self.question_receipts = {key: receipt for key, receipt in self.question_receipts.items()
                                          if receipt.bridge_id != bridge.id}
                if reason is not None:
                    self.bridge_error = str(reason)[:2000]
                self.diagnostics.record("server", "bridge_failed" if reason else "bridge_stopped", bridge=bridge.kind)
                response = {"ok": True, **bridge.status(self.mode)}
            if self.on_bridge_stop:
                try:
                    self.on_bridge_stop(bridge.kind, bridge.id)
                except Exception as exc:
                    reason = self.bridge_error or str(exc) or "无法关闭聊天传输。"
                    with self.work_lock:
                        self.bridge_error = reason[:2000]
                        bridge.chat.error = self.bridge_error
                        bridge.chat.revision += 1
                    self._notify_event()
                    raise RequestError(400, reason) from exc
            self._notify_event()
            return response

    def fail_bridge(self, bridge_id, reason):
        """A stale worker cannot stop the next bridge or overwrite its diagnostics."""
        try:
            self._stop_bridge(bridge_id, reason=reason)
        except RequestError:
            pass

    def _expire_tickets(self):
        now = time.monotonic()
        expired_any = False
        for key, receipt in list(self.question_receipts.items()):
            if receipt.expires <= now:
                del self.question_receipts[key]
                expired_any = True
        for key, ticket in list(self.pending.items()):
            if ticket.expires <= now:
                del self.pending[key]
                expired_any = True
                bridge = ticket.operation.bridge
                self.diagnostics.record("tool", "expired", tool=ticket.operation.tool,
                                        bridge=bridge.kind if bridge else "manual")
                if bridge:
                    if ticket.operation.batch_turn is not None:
                        self._expire_batch(bridge, ticket.operation)
                    else:
                        bridge.finish({"tool": ticket.operation.tool, "error": "本机预览已过期。"}, "expired")
        if expired_any:
            self._notify_event()

    def _accept(self, bridge, message_id, text):
        previous, fingerprint = bridge.start_turn(message_id, text)
        if previous:
            return previous
        try:
            request = parse_bridge_request(text)
        except ValueError:
            diagnostic = bridge.classify(text)
            if "error" not in diagnostic:
                raise
            if not diagnostic["retry"]:
                raise RequestError(409, "连续两次格式错误已反馈，请保留原文并等待用户确认。")
            retries = bridge.consecutive_format_errors() + 1
            tool = diagnostic.get("tool", "command")
            request = None
        else:
            tool = request["tool"]
        turn = bridge.turn = Turn(message_id, fingerprint, tool, tool)
        turn.entry = bridge.chat.begin_tool(tool)
        bridge.seen.add(message_id)
        if request is None:
            self.diagnostics.record("tool", "format_error", tool=tool, bridge=bridge.kind)
            bridge.format_error_count = retries
            bridge.format_error_sequence = bridge.chat.sequence
            bridge.format_error_tool = tool
            bridge.chat.record_rejected_request(turn.entry, text, diagnostic)
            turn.title = "命令格式错误，尚未执行" if tool == "command" else f"{tool} 请求格式错误，尚未执行"
            bridge.finish({"tool": tool, "code": "invalid_tool_request", "executed": False,
                           "error": diagnostic["error"]}, "failed")
            return turn.snapshot()
        if tool == "batch":
            return self._prepare_batch(bridge, turn, request["items"])
        try:
            if tool == "tool_help":
                result = self._tool_help(request["args"])
                turn.title = "查看工具说明"
                bridge.finish(result, "executed")
                return turn.snapshot()
            response = self._prepare(request, bridge)
        except Exception as exc:
            self.diagnostics.record("tool", "preview_error", tool=tool, bridge=bridge.kind, error=exc)
            reason = str(exc) if isinstance(exc, (ValueError, OSError)) else "本机工具无法生成预览。"
            kind = "command_error" if tool == "command" else "tool_error"
            bridge.chat.record_rejected_request(turn.entry, text, {"kind": kind, "tool": tool, "error": reason})
            bridge.finish({"tool": tool, "error": reason, "code": "tool_preview_error", "executed": False}, "error")
            return turn.snapshot()
        if isinstance(response, Operation):
            return response
        turn.preview = response
        bridge.chat.tool(turn.entry, "pending", preview_id=response["id"])
        return turn.snapshot()

    def _tool_help(self, args):
        result = tool_help(args, self.session_info["tasks"])
        if result.get("name") == "command" and self.mode == "all":
            if self.git_grant is not None:
                if self.git_grant.level == "read":
                    result["git_auto"] = "当前已开启只读 Git 自动执行（status/diff/log/show/branch 等检查命令），写入与远端操作需单独审批。"
                else:
                    result["git_auto"] = "当前已开启读写 Git 自动执行。可用 && 串联纯 Git 命令，配置修改或混用 Shell 仍需审批。"
                result["git_policy"] = self.git_grant.level
            trusted = self._allowlist_overview(self.allowlist.entries())["allowlist"]
            if trusted:
                result["trusted_commands"] = [
                    {"command": item["command"], "cwd": item["cwd"], **({"alias": item["alias"]} if item.get("alias") else {})}
                    for item in trusted
                ]
        return {**result, "tool": "tool_help"}

    def _prepare_batch(self, bridge, turn, items):
        # Caller holds work_lock. The begin_tool placeholder becomes the first
        # item's row; one chat row per item, queued until the driver reaches it.
        turn.title = f"批量工具请求 · {len(items)} 项"
        turn.items = tuple(items)
        turn.results = [None] * len(items)
        turn.entries = [turn.entry]
        turn.entry["tool"] = items[0]["tool"]
        bridge.chat.tool(turn.entry, "queued", title=_item_title(items[0]))
        for item in items[1:]:
            row = bridge.chat.begin_tool(item["tool"])
            bridge.chat.tool(row, "queued", title=_item_title(item))
            turn.entries.append(row)
        return Operation(turn, "batch", bridge)

    def _run_batch(self, op, reply_to_transport):
        # Runs items in order outside work_lock. An item needing approval mints
        # a ticket and returns; approve, deny and expiry paths resume the batch.
        turn, bridge = op.state, op.bridge
        started = time.monotonic()
        while True:
            with self.work_lock:
                self._expire_tickets()
                if not self._current_operation_bridge(bridge) or bridge.stopped or self.closing:
                    # Stopping already marked the item rows and discarded the
                    # turn; nothing further can be delivered to this chat.
                    return {"ok": True}
                index = turn.cursor
                if index >= len(turn.items):
                    self._complete_batch(turn, bridge)
                    return self._batch_finished(bridge, started)
                item = turn.items[index]
                prepared = None
                if item["tool"] == "command":
                    # Batch commands share the same authorization and review as single commands.
                    try:
                        prepared = self._prepare(item, bridge, batch=(turn, index))
                    except RequestError:
                        self._fail_remaining_batch(turn, bridge, index)
                        return turn.snapshot()
                    except (ValueError, OSError) as exc:
                        self._reject_batch_preview(turn, bridge, index, item, exc)
                        continue
                    if isinstance(prepared, dict):
                        turn.preview = {**prepared, "index": index + 1, "total": len(turn.items)}
                        bridge.chat.tool(turn.entries[index], "pending", preview_id=prepared["id"])
                        return turn.snapshot()
                elif item["tool"] != "tool_help" and (getattr(turn, "always_review", False) or item["tool"] not in POLICIES[self.mode]):
                    snapshot = self._mint_batch_ticket(turn, bridge, index, item)
                    if snapshot is not None:
                        return snapshot
                    continue
            if isinstance(prepared, Operation):
                # _perform releases the command reservation before continuing the batch.
                return self._perform(prepared, reply_to_transport)
            if item["tool"] == "tool_help":
                try:
                    result = self._tool_help(item["args"])
                    outcome = "executed"
                except ValueError as exc:
                    result, outcome = {"tool": "tool_help", "error": str(exc), "executed": False}, "error"
            else:
                try:
                    public, state = self.engine.preview(item)
                except (ValueError, OSError) as exc:
                    with self.work_lock:
                        if self._batch_item_live(bridge, turn, index):
                            self._reject_batch_preview(turn, bridge, index, item, exc)
                    continue
                with self.work_lock:
                    if not self._batch_item_live(bridge, turn, index):
                        continue
                    bridge.chat.tool(turn.entries[index], "running", title=public["title"], detail=public["detail"])
                with self.execution_lock:
                    try:
                        output = self.engine.execute(state)
                        result, outcome = {"tool": item["tool"], **output}, "executed"
                    except Exception as exc:
                        reason = str(exc) if isinstance(exc, (ValueError, OSError)) else "本机工具执行失败。"
                        result, outcome = {"tool": item["tool"], "error": reason}, "error"
                with self.work_lock:
                    if self._batch_item_live(bridge, turn, index):
                        bridge.finish_batch_item(index, public["title"], result, outcome)
                        turn.cursor = index + 1
                continue
            with self.work_lock:
                if self._batch_item_live(bridge, turn, index):
                    bridge.finish_batch_item(index, _item_title(item), result, outcome)
                    turn.cursor = index + 1

    @staticmethod
    def _batch_item_live(bridge, turn, index):
        # Caller holds work_lock. Execution is per-item: only the item the
        # driver started may record, and only while the bridge is still live.
        return bridge is not None and not bridge.stopped and turn.cursor == index

    def _mint_batch_ticket(self, turn, bridge, index, item):
        # Caller holds work_lock. Returns the pending snapshot, or None when
        # the item failed to preview and the driver should move on.
        try:
            public, state = self.engine.preview(item)
        except (ValueError, OSError) as exc:
            self._reject_batch_preview(turn, bridge, index, item, exc)
            return None
        if len(self.pending) >= self.max_pending:
            self._fail_remaining_batch(turn, bridge, index)
            return turn.snapshot()
        op = Operation(state, item["tool"], bridge, batch_turn=turn, batch_index=index, engine=self.engine)
        key = secrets.token_urlsafe(24)
        self.pending[key] = Ticket(time.monotonic() + self.ttl, op)
        bridge.chat.tool(turn.entries[index], "pending", title=public["title"], detail=public["detail"], preview_id=key)
        turn.preview = {**public, "id": key, "tool": item["tool"], "source": bridge.kind,
                        "index": index + 1, "total": len(turn.items)}
        return turn.snapshot()

    def _reject_batch_preview(self, turn, bridge, index, item, error):
        tool = item["tool"]
        reason = str(error)
        self.diagnostics.record("tool", "preview_error", tool=tool, bridge=bridge.kind, error=error)
        bridge.chat.record_rejected_request(turn.entries[index], json.dumps(item, ensure_ascii=False),
                                            {"kind": "tool_error", "tool": tool, "error": reason})
        bridge.finish_batch_item(index, _item_title(item),
                                 {"tool": tool, "error": reason, "code": "tool_preview_error", "executed": False}, "error")
        turn.cursor = index + 1

    def _execute_batch_item(self, op, reply_to_transport):
        # An approved read item runs lean: batch-level diagnostics plus
        # anomalies only. _perform continues the batch after this returns.
        turn, bridge, index = op.batch_turn, op.bridge, op.batch_index
        title = _item_title(turn.items[index])
        with self.execution_lock:
            try:
                output = self.engine.execute(op.state)
                result, outcome = {"tool": op.tool, **output}, "executed"
            except Exception as exc:
                reason = str(exc) if isinstance(exc, (ValueError, OSError)) else "本机工具执行失败。"
                result, outcome = {"tool": op.tool, "error": reason}, "error"
        with self.work_lock:
            if bridge.stopped or not self._current_operation_bridge(bridge):
                turn.results[index] = result
                turn.cursor = index + 1
            elif self._batch_item_live(bridge, turn, index):
                bridge.finish_batch_item(index, title, result, outcome)
                turn.cursor = index + 1
        return {"ok": True}

    def _fail_remaining_batch(self, turn, bridge, index):
        # Caller holds work_lock. The queue is saturated: fail everything that
        # has not started so the model gets one complete reply.
        for late in range(index, len(turn.items)):
            item = turn.items[late]
            bridge.finish_batch_item(late, _item_title(item),
                                     {"tool": item["tool"], "error": "待处理请求过多，请重新提交批量。",
                                      "executed": False}, "error")
        turn.cursor = len(turn.items)
        self._complete_batch(turn, bridge)

    def _complete_batch(self, turn, bridge, *, outcome=None):
        # Reserve a truthful receipt for each settled item before allocating
        # space to output. Include the outer array and its separators.
        final = [_batch_receipt(result) for result in turn.results]
        sizes = [_batch_item_size(receipt) for receipt in final]
        overhead = len(json.dumps({"results": []})) + 2 * (len(final) - 1)
        budget = MAX_BATCH_REPLY_BYTES - overhead - sum(sizes)
        for index, result in enumerate(turn.results):
            available = sizes[index] + budget
            size = _batch_item_size(result)
            if size > available:
                result = _compact_batch_result(result)
                size = _batch_item_size(result)
            if size <= available:
                final[index] = result
                budget += sizes[index] - size
        if outcome is None:
            outcome = "error" if any(row["state"] != "executed" for row in turn.entries) else "executed"
        turn.results = final
        bridge.finish_batch(outcome)

    def _expire_batch(self, bridge, op):
        # Caller holds work_lock. One expired approval time-boxes the whole
        # remaining batch: later items must not run unattended minutes later.
        turn = op.batch_turn
        for index in range(op.batch_index, len(turn.items)):
            item = turn.items[index]
            bridge.finish_batch_item(index, _item_title(item),
                                     {"tool": item["tool"], "error": "本机预览已过期。", "executed": False}, "expired")
        turn.cursor = len(turn.items)
        self._complete_batch(turn, bridge, outcome="expired")
        self.diagnostics.record("tool", "expired", tool="batch", bridge=bridge.kind)

    def _batch_finished(self, bridge, started):
        outcome = bridge.last["outcome"] if bridge.last else "executed"
        code = {"error": "execution_error", "cancelled": "cancelled", "expired": "expired",
                "interrupted": "interrupted"}.get(outcome, "executed")
        self.diagnostics.record("tool", code, tool="batch", bridge=bridge.kind,
                                duration_ms=int((time.monotonic() - started) * 1000))
        if bridge.turn is not None:
            return bridge.turn.snapshot()
        return {"ok": True}

    @staticmethod
    def _build_legacy_tasks(tasks):
        legacy = {}
        for name in sorted(tasks):
            argv = tuple(tasks[name])
            try:
                command = validate_command_text(legacy_task_command(argv))
            except ValueError:
                continue
            legacy.setdefault((command, "."), (name.strip()[:40], argv))
        return legacy

    def _allowlist_overview(self, entries):
        items = [
            {
                "command": entry["command"],
                "cwd": entry["cwd"],
                "program": entry["program"],
                "alias": entry.get("alias", ""),
                "source": entry.get("source", "user"),
            }
            for entry in entries
        ]
        seen = {(item["command"], item["cwd"]) for item in items}
        for (command, cwd), (alias, argv) in self.legacy_tasks.items():
            if (command, cwd) in seen:
                continue
            try:
                rule = self.engine.legacy_task_rule(alias, argv)
            except (ValueError, OSError):
                continue
            items.append({
                "command": rule["command"],
                "cwd": rule["cwd"],
                "program": rule["program"],
                "alias": rule["alias"],
                "source": "legacy_task",
            })
        result = {"allowlist": items}
        if self.allowlist.warning:
            result["allowlist_warning"] = self.allowlist.warning
        return result

    def _set_git_auto(self, enabled):
        if type(enabled) is not bool:
            raise RequestError(400, "Git 自动执行设置必须是布尔值。")
        return self._set_git_policy("write" if enabled else "off")

    def _set_git_policy(self, level):
        if not isinstance(level, str) or level not in GIT_POLICY_LEVELS:
            raise RequestError(400, "Git 自动执行档位必须是 off、read 或 write。")
        if level == "off":
            self.git_grant = None
        else:
            if self.mode != "all":
                raise RequestError(409, "请先切换到「全部允许」，再开启 Git 自动执行。")
            if self.git_grant is None or self.git_grant.level != level:
                try:
                    program = self.engine.git_program()
                except (ValueError, OSError) as exc:
                    raise RequestError(400, "找不到工作区之外可直接运行的 Git。") from exc
                self.git_grant = GitGrant(program, level=level)
        return {
            "git_auto": self.git_grant is not None,
            "git_policy": self.git_grant.level if self.git_grant else "off",
        }

    def _bind_allowlist_rule(self, command, cwd, *, alias="", source="user"):
        alias = validate_alias(alias)
        if not isinstance(source, str) or source not in {"user", "discovered"}:
            raise ValueError("受信任命令来源标记无效。")
        _, state = self.engine.preview({"tool": "command", "args": {"command": command, "cwd": cwd}})
        rule = self.engine.command_rule(self.engine.bind_direct_command(state))
        return {**rule, "alias": alias, "source": source}

    def _mutate_allowlist(self, command, cwd, *, adding, alias="", source="user"):
        # Caller holds work_lock. Removing a vanished command still works: only
        # insertion needs to open and identify the executable and directory.
        try:
            if adding:
                entries = self.allowlist.add(self._bind_allowlist_rule(command, cwd, alias=alias, source=source))
            else:
                self.legacy_tasks.pop((command, cwd), None)
                entries = self.allowlist.remove(command, cwd)
        except ValueError as exc:
            raise RequestError(400, str(exc)) from exc
        except OSError as exc:
            raise RequestError(400, "无法更新本机受信任命令配置。") from exc
        self.allowlist_revision += 1
        return self._allowlist_overview(entries)

    def _prepare(self, request, bridge=None, *, always_review=False, batch=None):
        tool = request["tool"]
        if tool == "run":
            raise ValueError("run 已合并至 command。请用 tool_help 查看 command 的受信任命令。")
        if tool == "mkdir":
            raise ValueError("mkdir 已合并至 write。写入文件时会一并创建缺少的父目录。")
        if tool == "ask_user":
            state = questions.prepare(request["args"])
            public = questions.preview(state)
        else:
            public, state = self.engine.preview(request)
        op = Operation(state, tool, bridge, engine=self.engine)
        if batch is not None:
            op.batch_turn, op.batch_index = batch
        if bridge:
            row = bridge.turn.entries[batch[1]] if batch is not None else bridge.turn.entry
            if batch is None:
                bridge.turn.title = public["title"]
            bridge.chat.tool(row, "running", title=public["title"], detail=public["detail"])
        recoverable = tool != "remove" or public.get("recoverable") is True
        if not always_review and recoverable and tool not in ("command", "ask_user") and tool in POLICIES[self.mode]:
            return op
        if tool == "command":
            legacy = self.legacy_tasks.get((state.content, state.path))
            if legacy:
                state = self.engine.bind_legacy_task(state, legacy[1])
                op.state = state
                public = {**public, "title": "运行启动任务 · " + legacy[0],
                          "detail": "直接运行配置的参数数组，不经 Shell。\n" + json.dumps(state.argv, ensure_ascii=False),
                          "program": state.argv[0]}
                if bridge:
                    if batch is None:
                        bridge.turn.title = public["title"]
                    bridge.chat.tool(row, "running", title=public["title"], detail=public["detail"])
            eligible = self.mode == "all" and (state.timeout_seconds is None or state.timeout_seconds <= MAX_AUTO_COMMAND_SECONDS)
            if eligible and not legacy:
                try:
                    op.bound_command = self.engine.bind_direct_command(state)
                except (ValueError, OSError):
                    pass  # A command unsuitable for direct execution still gets a standard review card.
            public = {**public, "command": state.content, "cwd": state.path,
                      "whitelistable": op.bound_command is not None}
            rule = None
            if op.bound_command is not None:
                rule = self.engine.command_rule(op.bound_command)
                public["program"] = rule["program"]
            if eligible and bridge and bridge.kind != "manual" and not always_review and not self.active_command and not self.closing:
                if self._authorize_command(op, rule):
                    return op
        if len(self.pending) >= self.max_pending:
            raise RequestError(429, "待处理请求过多，请先处理已有请求。")
        key = secrets.token_urlsafe(24)
        ttl = self.question_ttl if tool == "ask_user" else self.ttl
        self.pending[key] = Ticket(time.monotonic() + ttl, op)
        self.diagnostics.record("tool", "approval_required", tool=tool, bridge=bridge.kind if bridge else "manual")
        return {**public, "id": key, "tool": tool, "source": bridge.kind if bridge else "manual"}

    def _authorize_command(self, op, rule):
        matched = self.allowlist.match(rule["command"], rule["cwd"]) if rule else None
        legacy = self.legacy_tasks.get((op.state.content, op.state.path))
        if matched is not None and same_binding(matched, rule):
            state, authorization = op.bound_command, "allowlist"
            grant, legacy_argv = None, None
        elif legacy is not None:
            try:
                state = self.engine.bind_legacy_task(op.state, legacy[1])
            except (ValueError, OSError):
                state = None
            if state is not None:
                authorization = "allowlist"
                grant, legacy_argv = None, legacy[1]
            else:
                grant = self.git_grant
                if grant is None:
                    return False
                try:
                    state = self.engine.bind_git_command(op.state, grant.program, mode=grant.level)
                except (ValueError, OSError):
                    return False
                authorization, legacy_argv = "git", None
        else:
            grant = self.git_grant
            if grant is None:
                return False
            try:
                state = self.engine.bind_git_command(op.state, grant.program, mode=grant.level)
            except (ValueError, OSError):
                return False
            authorization, legacy_argv = "git", None
        # _perform releases this non-blocking reservation under all outcomes.
        # This prevents auto-approved commands from waiting in the queue.
        if not self.execution_lock.acquire(blocking=False):
            return False
        op.state = state
        op.authorization = authorization
        op.git_grant = grant
        op.legacy_argv = legacy_argv
        op.cancel_event = threading.Event()
        self.active_command = (secrets.token_urlsafe(24), op)
        return True

    def _command_authorized(self, op):
        if self.closing or self.mode != "all":
            return False
        if op.authorization == "git":
            return op.git_grant is not None and op.git_grant is self.git_grant
        if op.legacy_argv is not None:
            legacy = self.legacy_tasks.get((op.state.content, op.state.path))
            if legacy is None or legacy[1] != op.legacy_argv:
                return False
            try:
                rechecked = self.engine.bind_legacy_task(op.state, op.legacy_argv)
            except (ValueError, OSError):
                return False
            return same_binding(self.engine.command_rule(rechecked), self.engine.command_rule(op.state))
        rule = self.engine.command_rule(op.state)
        matched = self.allowlist.match(rule["command"], rule["cwd"])
        return matched is not None and same_binding(matched, rule)

    def _approve(self, key, *, remember=False):
        with self.work_lock:
            self._expire_tickets()
            ticket = self.pending.get(key) if isinstance(key, str) else None
            bridge = ticket.operation.bridge if ticket else None
            verify = self.on_bridge_verify if bridge and bridge.kind == "mac" and ticket.operation.tool != "ask_user" else None
            if not verify:
                op = self._claim_approval(key, remember)
        if verify:
            # Keep the original ticket cancellable while the Mac worker checks
            # the bound native turn. Only consume it if it is still live.
            try:
                verify(bridge.id, key, ticket.expires)
            except ValueError as error:
                with self.work_lock:
                    self._expire_tickets()
                raise RequestError(409, str(error)) from error
            with self.work_lock:
                self._expire_tickets()
                self._match(bridge.id)
                if self.closing or self.pending.get(key) is not ticket:
                    raise RequestError(409, "本次批准已失效，请核对当前操作。")
                op = self._claim_approval(key, remember)
        return self._perform(op, reply_to_transport=False)

    def _claim_approval(self, key, remember):
        if not remember or not isinstance(key, str) or key not in self.pending:
            return self._consume(key, False)
        candidate = self.pending[key].operation
        if candidate.tool != "command" or candidate.bound_command is None or self.mode != "all":
            raise RequestError(409, "当前命令无法加入白名单。请核对后选择单次批准。")
        rules = self.allowlist.entries()
        if self.allowlist.warning:
            raise RequestError(409, "白名单暂不可用。请核对后选择单次批准。")
        op = self._consume(key, False)
        op.state = op.bound_command
        op.remember_revision = self.allowlist_revision
        op.remember_rules = rules
        return op

    def _consume(self, key, cancel, *, user_feedback=None):
        if user_feedback is not None:
            if not cancel:
                raise RequestError(400, "反馈仅用于拒绝操作。")
            if not isinstance(user_feedback, str) or "\x00" in user_feedback:
                raise RequestError(400, "拒绝意见应为文本。")
            try:
                size = len(user_feedback.encode("utf-8"))
            except UnicodeEncodeError as exc:
                raise RequestError(400, "拒绝意见含无效字符。") from exc
            if size > 2000:
                raise RequestError(400, "拒绝意见最多 2,000 字节。")
        if not isinstance(key, str) or key not in self.pending:
            receipt = self.question_receipts.get(key) if isinstance(key, str) else None
            if cancel and receipt and receipt.result.get("cancelled"):
                return {"ok": True, "result": receipt.result}
            raise RequestError(409, "预览已过期、已取消或已执行，请重新预览。")
        op = self.pending[key].operation
        if op.tool == "ask_user":
            if not cancel:
                raise RequestError(409, "请填写答案并提交，或取消本次提问。")
            result = {"tool": "ask_user", "cancelled": True, "status": "cancelled", "message": "用户取消了本次提问。"}
            if user_feedback:
                result["user_feedback"] = user_feedback
            self._finish_questions(key, op, result, "cancelled")
            return {"ok": True, "result": result}
        if not cancel and op.tool == "command":
            if self.active_command or self.closing:
                raise RequestError(409, "工作台正在关闭或上一条临时命令尚未结束。")
            op.cancel_event = threading.Event()
            self.active_command = (key, op)
            if not op.bridge:
                self.last_manual_command = None
        del self.pending[key]
        if op.bridge:
            op.bridge.turn.preview = None
        if not cancel:
            if op.bridge:
                row = (op.bridge.turn.entries[op.batch_index]
                       if op.batch_turn is not None else op.bridge.turn.entry)
                op.bridge.chat.tool(row, "running")
            return op
        self.diagnostics.record("tool", "cancelled", tool=op.tool, bridge=op.bridge.kind if op.bridge else "manual")
        result = {"tool": op.tool, "cancelled": True, "status": "cancelled", "message": "用户拒绝了本次操作。"}
        if user_feedback:
            result["user_feedback"] = user_feedback
        if op.bridge and op.batch_turn is not None:
            # A denied item is one result; the batch continues with the rest.
            turn = op.batch_turn
            op.bridge.finish_batch_item(op.batch_index, _item_title(turn.items[op.batch_index]), result, "cancelled")
            turn.cursor = op.batch_index + 1
            return Operation(turn, "batch", op.bridge)
        if op.bridge:
            op.bridge.finish(result, "cancelled")
        return {"ok": True, "result": result}

    def _manual_question(self, key):
        if isinstance(key, str):
            ticket = self.pending.get(key)
            if ticket and ticket.operation.tool == "ask_user" and not ticket.operation.bridge:
                return {"preview": {**questions.preview(ticket.operation.state), "id": key,
                                    "tool": "ask_user", "source": "manual"}}
            receipt = self.question_receipts.get(key)
            if receipt and not receipt.bridge_id:
                return {"result": receipt.result}
        raise RequestError(409, "手工提问已失效或不属于这张票据。")

    def _answer_questions(self, key, answers):
        ticket = self.pending.get(key) if isinstance(key, str) else None
        if ticket and ticket.operation.tool == "ask_user":
            op = ticket.operation
            result = questions.result(op.state, answers)
            self._finish_questions(key, op, result, "executed")
            return {"result": result}
        receipt = self.question_receipts.get(key) if isinstance(key, str) else None
        if receipt and "answers" in receipt.result:
            previous = {qid: {"selected": value["selected"], "text": value["text"]}
                        for qid, value in receipt.result["answers"].items()}
            if answers == previous:
                return {"result": receipt.result}
        raise RequestError(409, "提问已失效或已提交，不能更改答案。")

    def _finish_questions(self, key, op, result, outcome):
        # The caller holds work_lock: submit/cancel/stop can produce only one result.
        del self.pending[key]
        self.diagnostics.record("tool", outcome, tool="ask_user", bridge=op.bridge.kind if op.bridge else "manual")
        if op.bridge:
            op.bridge.finish(result, outcome)
        if len(self.question_receipts) >= self.max_question_receipts:
            del self.question_receipts[next(iter(self.question_receipts))]
        self.question_receipts[key] = QuestionReceipt(time.monotonic() + self.question_ttl,
                                                      op.bridge.id if op.bridge else None, result)

    def _perform(self, op, reply_to_transport):
        if op.cancel_event is None:
            response = self._execute(op, reply_to_transport)
        else:
            result = None
            try:
                response = self._execute(op, reply_to_transport)
                # A bridged turn returns its snapshot instead of {"result": ...};
                # only the manual receipt below needs the raw result.
                result = response.get("result") if isinstance(response, dict) else None
            finally:
                try:
                    with self.work_lock:
                        if result is not None and not op.bridge:
                            self.last_manual_command = (self.active_command[0], result)
                        self.active_command = None
                finally:
                    if op.authorization:
                        self.execution_lock.release()
        if op.batch_turn is not None and isinstance(response, dict) and response.get("ok"):
            # Every per-item lock is released here, so the rest of the batch
            # continues in this worker, including further command items.
            return self._run_batch(Operation(op.batch_turn, "batch", op.bridge), reply_to_transport)
        if op.tool == "undo" and op.undo_remaining:
            continuation = self._undo_checkpoints(op.undo_remaining)
            return {**response, **continuation}
        if op.bridge and op.bridge.kind == "manual":
            return self._manual_batch_status()
        return response

    def _remember_command(self, op, outcome):
        # Caller holds work_lock. Both authorization and the exact preview-time
        # binding belong to the approval that actually performed this operation.
        if outcome != "executed":
            return {"allowlist_saved": False, "allowlist_warning": "命令未成功完成，未加入白名单。"}
        if (self.closing or self.mode != "all" or self.allowlist_revision != op.remember_revision
                or (op.bridge and (not self._current_operation_bridge(op.bridge) or op.bridge.stopped))):
            return {"allowlist_saved": False, "allowlist_warning": "工作台状态已变化，未加入白名单。"}
        try:
            self.allowlist.add(self.engine.command_rule(op.state), expected=op.remember_rules)
        except (OSError, ValueError):
            return {"allowlist_saved": False, "allowlist_warning": "命令已完成，无法保存白名单。"}
        self.allowlist_revision += 1
        return {"allowlist_saved": True}

    def _execute(self, op, reply_to_transport):
        if op.tool == "batch":
            return self._run_batch(op, reply_to_transport)
        if op.batch_turn is not None and op.tool != "command":
            # Read items run lean. Command items keep the full single-command
            # machinery: the allowlist reservation, cancel events and receipts.
            return self._execute_batch_item(op, reply_to_transport)
        # Keep commands in order without blocking stop, status, or the policy controls.
        # Operations waiting behind another command must recheck their bridge before starting.
        # Auto-approved work reserves the lock at dispatch instead of waiting
        # behind another operation. Its caller releases the reservation.
        with nullcontext() if op.authorization else self.execution_lock:
            if op.engine is not None and op.engine is not self.engine:
                raise RequestError(409, "工作区已切换，请重新预览操作。")
            authorized = True
            if op.bridge:
                with self.work_lock:
                    if op.batch_turn is None:
                        self._match(op.bridge.id)
                        turn = op.bridge.turn
                    else:
                        # A batch turn object survives even a stopped bridge,
                        # so the item result is never lost.
                        turn = op.batch_turn
                    if op.authorization:
                        authorized = self._command_authorized(op)
            started = time.monotonic()
            with self.work_lock:
                op.started_at = started
            if op.cancel_event is not None:
                self._notify_event()
            bridge_kind = op.bridge.kind if op.bridge else "manual"
            try:
                if not authorized:
                    label = "Git" if op.authorization == "git" else "白名单"
                    result = {"tool": op.tool, "executed": False, "error": f"{label}授权已变化，请重新提交命令并核对。"}
                    outcome = "error"
                else:
                    if op.cancel_event is None:
                        output = self.engine.execute(op.state)
                    else:
                        def _record_live(text, trunc):
                            with self.work_lock:
                                op.live_output = text
                                op.live_truncated = bool(trunc)
                            self._notify_event()
                        op.cancel_event.on_output = _record_live
                        output = self.engine.execute(op.state, cancel_event=op.cancel_event)
                    result = {"tool": op.tool, **output}
                    if op.tool == "undo":
                        with self.work_lock:
                            self._note_undo(result)
                    failed_run = op.tool in {"run", "command"} and (result.get("timed_out") or result.get("exit_code", 0) != 0)
                    outcome = "error" if failed_run else "executed"
                    if op.tool == "command" and result.get("cancelled"):
                        outcome = "interrupted"
            except Exception as exc:
                self.diagnostics.record("tool", "execution_error", tool=op.tool, bridge=bridge_kind,
                                        duration_ms=int((time.monotonic() - started) * 1000), error=exc)
                if not op.bridge and op.tool != "command":
                    if isinstance(exc, (ValueError, OSError)):
                        raise
                    raise RequestError(500, "本机工具执行失败。") from exc
                reason = str(exc) if isinstance(exc, (ValueError, OSError)) else "本机工具执行失败。"
                result = {"tool": op.tool, "error": reason}
                outcome = "error"
            else:
                code = outcome
                if outcome == "error":
                    code = "timed_out" if result.get("timed_out") else "execution_error"
                if op.batch_turn is None or outcome != "executed":
                    # Batch items keep the timeline to anomalies plus the
                    # batch-level summary event.
                    self.diagnostics.record("tool", code, tool=op.tool, bridge=bridge_kind,
                                            duration_ms=int((time.monotonic() - started) * 1000))
            if op.authorization and authorized:
                result["authorization"] = op.authorization
            receipt = {"result": result}
            if op.remember_revision is not None:
                with self.work_lock:
                    result = {**result, **self._remember_command(op, outcome)}
                receipt = {"result": result}
            if op.bridge and op.batch_turn is not None:
                with self.work_lock:
                    if op.bridge.stopped or not self._current_operation_bridge(op.bridge):
                        # Rows are already stop-marked; keep the result with the
                        # batch turn for a transcript that may still be viewed.
                        turn.results[op.batch_index] = result
                        turn.cursor = op.batch_index + 1
                        return {"ok": True}
                    if self._batch_item_live(op.bridge, turn, op.batch_index):
                        title = turn.entries[op.batch_index]["title"]
                        op.bridge.finish_batch_item(op.batch_index, title, result, outcome)
                        turn.cursor = op.batch_index + 1
                return {"ok": True}
            if op.bridge or op.remember_revision is not None:
                with self.work_lock:
                    if op.bridge:
                        if op.bridge.stopped and op.cancel_event is not None:
                            # Keep the actual local outcome with the original session.
                            reply = json.dumps({"result": result}, ensure_ascii=False)
                            op.bridge.chat.finish_tool(turn.entry, outcome, turn.title, result, reply,
                                                       delivery="undelivered")
                        self._match(op.bridge.id)
                        op.bridge.finish(result, outcome)
                        if reply_to_transport:
                            return op.bridge.turn.snapshot()
        return receipt

    def shutdown(self):
        with self.work_lock:
            self.closing = True
        self._notify_event()
        super().shutdown()

    def server_close(self):
        with self.work_lock:
            self.closing = True
            if self.active_command:
                self.active_command[1].cancel_event.set()
        self._notify_event()
        super().server_close()
        self._archive_chat(self.bridge)


class DeskHandler(BaseHTTPRequestHandler):
    server_version = "GeminiLocalDesk"
    observed_operations = frozenset({"chat/send", "bridge/request", "bridge/ack", "bridge/delivered", "bridge/answer",
                                     "command/stop", "questions/submit"})

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, fmt, *args):
        # Do not persist paths, prompts, or decisions.
        pass

    def reply(self, status, data, mime="application/json; charset=utf-8"):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=True).encode("ascii")
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                         "style-src 'self'; connect-src 'self'; img-src 'self' data:; "
                         "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def _serve_events(self):
        origin = self.headers.get("Origin")
        if origin is not None and origin != self.server.origin:
            self.reply(403, {"error": "请在本机工作台操作。"})
            return
        token = self.headers.get("X-Desk-Token", "")
        if not token.isascii() or not hmac.compare_digest(token, self.server.token):
            self.reply(403, {"error": "连接已失效，请从终端重新打开完整地址。"})
            return
        with self.server._event_cond:
            if self.server.closing or self.server._sse_clients >= self.server._max_sse_clients:
                self.reply(503, {"error": "事件流连接过多或工作台正在关闭。"})
                return
            self.server._sse_clients += 1
        try:
            self.connection.settimeout(25)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.close_connection = True
            with self.server._event_cond:
                seq = self.server._event_seq
            self.wfile.write(f'data: {{"seq":{seq}}}\n\n'.encode("ascii"))
            self.wfile.flush()
            while not self.server.closing:
                with self.server._event_cond:
                    if self.server._event_seq == seq and not self.server.closing:
                        self.server._event_cond.wait(timeout=15.0)
                    if self.server.closing:
                        break
                    next_seq = self.server._event_seq
                if next_seq != seq:
                    seq = next_seq
                    self.wfile.write(f'data: {{"seq":{seq}}}\n\n'.encode("ascii"))
                else:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
            pass
        finally:
            with self.server._event_cond:
                self.server._sse_clients = max(0, self.server._sse_clients - 1)

    def do_GET(self):
        if self.headers.get("Host") != self.server.authority:
            self.reply(403, {"error": "仅允许指定的本机地址。"})
        elif self.path == "/api/events":
            self._serve_events()
        elif self.path.startswith("/?launch="):
            code = self.path[len("/?launch="):]
            if self.server.consume_launch(code):
                self.send_response(302)
                self.send_header("Location", f"/#{self.server.token}")
                self.send_header("Content-Length", "0")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
            else:
                self.reply(403, {"error": "启动链接已失效，请从终端复制完整地址。"})
        elif self.path in self.server.assets:
            self.reply(200, *self.server.assets[self.path])
        else:
            self.reply(404, {"error": "找不到这个页面。"})

    def do_POST(self):
        operation = self.path[5:] if self.path.startswith("/api/") else ""
        observed = operation in OPERATIONS and not operation.startswith("diagnostics/")
        authenticated = False
        error = None
        try:
            body = self.read_authenticated_body()
            authenticated = True
            payload = self.server.dispatch(self.path, body)
        except RequestError as exc:
            status, payload = exc.status, {"error": str(exc)}
        except (ValueError, OSError) as exc:
            status, payload = 400, {"error": str(exc)}
        except Exception as exc:
            status, payload = 500, {"error": "工作台发生内部错误，可导出诊断信息。"}
            error = exc
        else:
            status = 200
        if authenticated and observed and (status >= 400 or operation in self.observed_operations):
            code = "internal_error" if status >= 500 else "request_failed" if status >= 400 else "completed"
            self.server.diagnostics.record("http", code, status=status, operation=operation, error=error)
        try:
            self.reply(status, payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def read_authenticated_body(self):
        if (self.headers.get("Host") != self.server.authority
                or self.headers.get("Origin") != self.server.origin):
            raise RequestError(403, "请在本机工作台操作。")
        token = self.headers.get("X-Desk-Token", "")
        if not token.isascii() or not hmac.compare_digest(token, self.server.token):
            raise RequestError(403, "连接已失效，请从终端重新打开完整地址。")
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "请求需要 application/json。")
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError as exc:
            raise RequestError(411, "请求缺少有效长度。") from exc
        if self.path in ("/api/diagnostics/export", "/api/diagnostics/event") and size > MAX_DIAGNOSTICS_BODY:
            raise RequestError(413, "诊断请求超过 16 KiB。")
        if not 1 <= size <= 1024 * 1024:
            raise RequestError(413, "请求大小必须介于 1 字节与 1 MiB 之间。")
        return decode(self.rfile.read(size).decode("utf-8"))
