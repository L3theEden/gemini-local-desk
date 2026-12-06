"""Route completed native chat turns through the same approval queue as the web bridge."""

import sys
import threading
import time
import uuid
from concurrent.futures import Future, TimeoutError as FutureTimeout

from .mac_ax import MacBridgeError


def open_mac_chat():
    if sys.platform != "darwin":
        raise ValueError("Gemini Mac App 自动连接需要 macOS。")
    from .mac_chat import MacChat
    return MacChat()


class DesktopBridge:
    reply_hint_after = 120

    def __init__(self, server, factory=open_mac_chat, interval=0.65):
        self.server = server
        self.factory = factory
        self.interval = interval
        self.lock = threading.Lock()
        self.active = None
        self.bookmark = None
        self.approval_lock = threading.Lock()
        self.approval = None
        server.on_bridge_start = self.start
        server.on_bridge_stop = self.stop
        server.on_bridge_resume = self.resume
        server.on_bridge_can_resume = self.can_resume
        server.on_bridge_pair = self.pair
        server.on_bridge_verify = self.verify_approval
        server.on_bridge_withdraw = self.withdraw_approval

    def _record(self, code, **metrics):
        diagnostics = getattr(self.server, "diagnostics", None)
        if diagnostics is not None:
            diagnostics.record("mac", code, **metrics)

    def start(self, kind, bridge, prompt):
        if kind == "mac":
            self._connect(bridge, lambda chat: chat.start(prompt))

    def pair(self, bridge, prompt, expected_reply):
        self._connect(bridge, lambda chat: chat.pair(prompt, expected_reply), connected_code="paired")

    def can_resume(self, bridge):
        with self.lock:
            return self.active is None and self.bookmark is not None and self.bookmark[0] == bridge

    def resume(self, old_bridge, new_bridge):
        self._connect(new_bridge, previous=old_bridge, connected_code="resumed")

    def verify_approval(self, bridge, ticket, expires):
        # Only the transport worker touches MacChat. Request a fresh observation
        # that starts after the user's click, bound to this exact preview.
        observation = Future()
        with self.lock:
            if not self.active or self.active[0] != bridge:
                self._record("approval_invalidated")
                raise ValueError("Gemini Mac App 连接已更换，请核对当前操作。")
            with self.approval_lock:
                if self.approval is not None:
                    raise ValueError("上一条批准正在核对，请稍候。")
                self.approval = (bridge, ticket, observation)
        try:
            while True:
                remaining = expires - time.monotonic()
                if remaining <= 0:
                    raise FutureTimeout
                try:
                    error = observation.result(timeout=remaining)
                    break
                except FutureTimeout:
                    # A timed condition wait can finish slightly early on some
                    # platforms. Only the original absolute ticket deadline is
                    # authoritative; retry without extending that deadline.
                    continue
            if error:
                raise ValueError(error)
        except FutureTimeout:
            self._record("approval_timeout")
            raise ValueError("本机预览在核对原聊天期间已过期，本次批准未执行。") from None
        finally:
            with self.approval_lock:
                if self.approval and self.approval[2] is observation:
                    self.approval = None

    def withdraw_approval(self, bridge, ticket):
        self._resolve_approval(bridge, "这次操作已拒绝，本次批准已失效。", ticket=ticket)

    def _resolve_approval(self, bridge, reason=None, *, ticket=None, observation=None):
        # This short lock never spans AX calls, so rejecting a ticket does not
        # wait behind a result send. A late check cannot authorize a later click.
        with self.approval_lock:
            pending = self.approval
            if (pending and pending[0] == bridge and (ticket is None or ticket == pending[1])
                    and (observation is None or observation is pending[2])):
                self.approval = None
                pending[2].set_result(reason)

    def _connect(self, bridge, bind=None, *, previous=None, connected_code="connected"):
        # Bind synchronously; a failed attempt leaves the last good marker usable.
        stopped = threading.Event()
        with self.lock:
            if self.active:
                self._record("connect_failed")
                raise ValueError("请先断开当前 Gemini Mac App 连接。")
            if bind is None and (not self.bookmark or self.bookmark[0] != previous):
                self._record("connect_failed")
                raise ValueError("找不到这次连接的聊天标记，请用配对码连接当前聊天。")
            marker = self.bookmark[1] if bind is None else None
            self.active = (bridge, stopped)
        chat = None
        try:
            chat = self.factory()
            if bind is not None:
                bind(chat)
                marker = chat.marker
            else:
                chat.resume(marker)
            worker = threading.Thread(target=self.follow, args=(bridge, chat, stopped),
                                      name="localdesk-mac-chat", daemon=True)
            with self.lock:
                if stopped.is_set():
                    raise ValueError("Gemini Mac App 连接已停止。")
                worker.start()
                self.bookmark = (bridge, marker)
                self._record(connected_code)
        except Exception as error:
            self._record(error.code if isinstance(error, MacBridgeError) else "connect_failed")
            self.stop("mac", bridge)
            if chat is not None:
                chat.stop()
            raise

    def stop(self, kind, bridge):
        if kind != "mac":
            return
        with self.lock:
            if self.active and self.active[0] == bridge:
                self.active[1].set()
                self.active = None
                if self.bookmark and self.bookmark[0] == bridge:
                    self._record("disconnected")
                self._resolve_approval(bridge, "Gemini Mac App 连接已停止，本次批准已失效。")

    def close(self):
        with self.lock:
            self.bookmark = None
            if self.active:
                self.active[1].set()
                self._resolve_approval(self.active[0], "工作台已关闭，本次批准已失效。")
                self.active = None

    def follow(self, bridge, chat, stopped):
        def call(action, **body):
            return self.server.dispatch("/api/bridge/" + action, {"bridge": bridge, **body})

        waiting_for_draft = False
        waiting_since = None
        delay_reported = False
        transient_window_errors = 0
        failure_code = "transport_failed"
        try:
            # Wait for the verified connection to be published before the first RPC.
            with self.server.lifecycle_lock:
                pass
            while not stopped.wait(self.interval):
                state = call("status")
                if state["state"] == "stopped":
                    return
                outbound = state.get("outbound")
                if state["state"] != "idle" or outbound:
                    waiting_since, delay_reported = None, False
                observation = None
                with self.approval_lock:
                    pending = self.approval
                if pending and pending[0] == bridge:
                    if state.get("preview", {}).get("id") == pending[1]:
                        observation = pending[2]
                    else:
                        self._record("approval_invalidated")
                        self._resolve_approval(bridge, "原审批已失效，请核对当前操作。", observation=pending[2])
                if state["state"] == "pending":
                    # Withdraw approval if the native user moves on or changes chats.
                    failure_code = "approval_invalidated"
                    chat.check_tool_turn()
                    failure_code = "transport_failed"
                    if observation is not None:
                        self._resolve_approval(bridge, observation=observation)
                if state["state"] == "done" or outbound:
                    tool_reply = state["state"] == "done"
                    payload = state["reply"] if tool_reply else outbound["text"]
                    # Synchronize with stop: once it returns, no native send can begin.
                    with self.lock:
                        if stopped.is_set():
                            return
                        if not waiting_for_draft:
                            self._record("send_started")
                        started = time.monotonic()
                        failure_code = "send_failed"
                        sent = chat.send(payload, wait_for_draft=True)
                        failure_code = "transport_failed"
                    if not sent:
                        if not waiting_for_draft:
                            self._record("draft_blocked")
                            call("activity", state="waiting_user", text="Gemini Mac App 的输入框已有草稿。请处理草稿，工作台会继续发送。")
                        waiting_for_draft = True
                        continue
                    waiting_for_draft = False
                    if tool_reply:
                        call("ack", id=state["id"])
                    else:
                        call("delivered", id=outbound["id"])
                    self._record("send_delivered", duration_ms=min(3600000, int((time.monotonic() - started) * 1000)))
                elif state["state"] == "idle":
                    failure_code = "reply_read_failed"
                    try:
                        text = chat.poll()
                    except MacBridgeError as error:
                        if error.code in {"window_unavailable", "window_changed"} and transient_window_errors < 2:
                            transient_window_errors += 1
                            continue
                        raise
                    transient_window_errors = 0
                    failure_code = "transport_failed"
                    if stopped.is_set():
                        return
                    if not text:
                        if state.get("chat_state") == "ready" and chat.awaiting_reply:
                            call("activity", state="generating")
                        if state.get("chat_state") in {"connecting", "generating", "waiting_user"}:
                            if waiting_since is None:
                                waiting_since = time.monotonic()
                            elif not delay_reported and time.monotonic() - waiting_since >= self.reply_hint_after:
                                self._record("reply_delayed")
                                call("activity", state="waiting_user",
                                     text="Gemini Mac App 尚未返回完整回答。可查看原窗口的网络或登录提示，工作台仍在等待。")
                                delay_reported = True
                        else:
                            waiting_since, delay_reported = None, False
                        continue
                    self._record("reply_received")
                    waiting_since, delay_reported = None, False
                    classification = call("classify", text=text)
                    kind = classification["kind"]
                    retry = classification.get("retry") is True and not chat.awaiting_reply
                    if kind != "request" and not retry:
                        flags = {"command_error": "command_candidate", "tool_error": "tool_candidate"}
                        fields = {flags[kind]: True} if kind in flags else {}
                        call("answer", id=state.get("question_id") or uuid.uuid4().hex, text=text, **fields)
                        if chat.awaiting_reply:
                            call("activity", state="generating")
                        continue
                    failure_code = "approval_invalidated"
                    chat.check_tool_turn()
                    failure_code = "transport_failed"
                    call("request", id=uuid.uuid4().hex, text=text)
        except Exception as error:
            if not stopped.is_set():
                code = error.code if isinstance(error, MacBridgeError) else failure_code
                if failure_code == "approval_invalidated" and code != failure_code:
                    self._record(failure_code)
                self._record(code)
                reason = str(error) or "与 Gemini Mac App 的连接已中断。"
                self._resolve_approval(bridge, reason)
                self.server.fail_bridge(bridge, reason)
        finally:
            chat.stop()
