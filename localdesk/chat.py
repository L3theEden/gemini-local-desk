"""Local chat transcript and delivery state. All access is under the Desk lock."""

import hashlib
import json
import secrets


MAX_HISTORY = 512 * 1024
MAX_MESSAGES = 120
MAX_IDS = 2048
MAX_ANSWER = 256 * 1024
MAX_DISPLAY = 96 * 1024
MAX_DRAFT = 12 * 1024
MAX_TOOL_RESULT = 16 * 1024


class RequestError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _id(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 256:
        raise RequestError(400, "消息需要有效的 ID。")
    return value


def _text(value, limit, *, allow_empty=False):
    if not isinstance(value, str) or "\x00" in value or (not allow_empty and not value.strip()):
        raise RequestError(400, "请输入非空消息。")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise RequestError(400, "消息含有无效字符。") from exc
    if len(encoded) > limit:
        raise RequestError(413, "消息超过本次传输大小上限。")
    return encoded


def _clip(text, budget):
    raw = text.encode("utf-8", errors="surrogatepass")
    if len(raw) <= budget:
        return text, False
    return raw[:budget].decode("utf-8", errors="ignore"), True


def request_bytes(text):
    # A JSON transport can carry unpaired UTF-16 code units in malformed
    # model text. Keep their identity for diagnostics and replay detection.
    if not isinstance(text, str) or not 1 <= len(text) <= 1024 * 1024:
        raise RequestError(400, "工具请求不是有效的文本。")
    raw = text.encode("utf-8", errors="surrogatepass")
    if len(raw) > 1024 * 1024:
        raise RequestError(413, "工具请求超过 1 MiB。")
    return raw


def _preview_length(upper, encode):
    low, high = 0, min(upper, MAX_TOOL_RESULT)
    while low < high:
        length = (low + high + 1) // 2
        if len(encode(length).encode("utf-8")) <= MAX_TOOL_RESULT:
            low = length
        else:
            high = length - 1
    return low


def _history_result(result, reply):
    # These replies are bounded by the number of questions, choices and text
    # length. Keep complete answers so a restored transcript can show each one.
    if result.get("tool") == "ask_user":
        return reply, False
    shown, truncated = _clip(reply, MAX_TOOL_RESULT)
    if not truncated:
        return shown, False
    collections = {"list": "entries", "search": "matches", "read": "files"}
    collection = collections.get(result.get("tool"))
    if collection and isinstance(result.get(collection), list):
        compact = json.dumps({"result": result}, ensure_ascii=False, separators=(",", ":"))
        if len(compact.encode("utf-8")) <= MAX_TOOL_RESULT:
            return compact, False
        field, values = collection, result[collection]
        summary = {key: value for key, value in result.items() if key != field}
        summary[{"entries": "entry_count", "matches": "match_count", "files": "file_count"}[field]] = len(values)
    elif result.get("tool") in {"run", "command"} and isinstance(result.get("output"), str):
        field, values = "output", result["output"]
        summary = {key: result[key] for key in ("tool", "task", "shell", "cwd", "timeout_seconds", "cancelled",
                                                "exit_code", "timed_out", "output_truncated", "cleanup_warning",
                                                "authorization", "duration_ms")
                   if key in result}
    elif result.get("tool") == "read" and isinstance(result.get("text"), str):
        field, values = "text", result["text"]
        summary = {key: value for key, value in result.items() if key != "text"}
    else:
        return shown, True

    def encode(visible):
        return json.dumps({"result": {**summary, field: visible}}, ensure_ascii=False, separators=(",", ":"))

    if field == "files":
        # Prioritize a path and its metadata/error for every file, including
        # later ones. The actual JSON cost includes escapes as well as UTF-8.
        metadata = [dict(item, text="") if "text" in item else item for item in values]
        count = _preview_length(len(metadata), lambda n: encode(metadata[:n]))
        retained = values[:count]

        def encode_texts(length):
            return encode([dict(item, text=item["text"][:length]) if "text" in item else item for item in retained])

        longest = max((len(item.get("text", "")) for item in retained), default=0)
        return encode_texts(_preview_length(longest, encode_texts)), True

    # Keep the end of shell output and of a named task whose earlier output
    # already fell outside the engine's collection limit.
    keep_tail = result.get("tool") == "command" or (result.get("tool") == "run" and result.get("output_truncated"))

    def encode_preview(length):
        visible = values[len(values) - length:] if keep_tail else values[:length]
        return encode(visible)

    return encode_preview(_preview_length(len(values), encode_preview)), True


def estimate_tokens(text):
    """CJK-aware token estimate; every consumer must label it as estimated."""
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff")
    return cjk + (len(text) - cjk) // 4


class Chat:
    def __init__(self):
        self.revision = 0
        self.messages = []
        self.sizes = {}
        self.total = self.sequence = 0
        self.truncated = False
        self.question_id = None
        self.handshake = False
        self.opening_pending = False
        self.outbound = None
        self.activity = "idle"
        self.activity_id = None
        self.draft = ""
        self.external_tool = False
        self.sent = {}
        self.answers = {}
        self.latest_full_answer = None
        self.error = None
        self.journal = None
        self.first_goal = None

    def bind_journal(self, journal):
        """Persist display rows only. Historical sessions never restore live state."""
        self.journal = journal
        for row in self.messages:
            journal.record(row)

    def _size_row(self, row):
        key = row["id"]
        size = sum(len(v.encode("utf-8", errors="replace")) for v in row.values() if isinstance(v, str))
        self.total += size - self.sizes.get(key, 0)
        self.sizes[key] = size
        while len(self.messages) > MAX_MESSAGES or self.total > MAX_HISTORY:
            oldest = self.messages.pop(0)
            if self.latest_full_answer and self.latest_full_answer[0] == oldest["id"]:
                self.latest_full_answer = None
            self.total -= self.sizes.pop(oldest["id"])
            self.truncated = True
        self.revision += 1
        if self.journal:
            self.journal.record(row)

    def _append(self, role, text, **fields):
        self.sequence += 1
        row = {"id": f"m{self.sequence}", "role": role, "text": text, **fields}
        self.messages.append(row)
        self._size_row(row)
        return row

    def start(self, question):
        if question and self.first_goal is None:
            self.first_goal = question
        self.question_id = "open-" + secrets.token_urlsafe(18)
        self.handshake = not bool(question)
        self.opening_pending = True
        self.sent[self.question_id] = hashlib.sha256(question.encode("utf-8")).digest()
        if question:
            self._append("user", question, state="queued")
        self.revision += 1

    def context_estimate(self):
        """Estimated context pressure of this chat from its own rows."""
        estimated = turns = 0
        for row in self.messages:
            if row["role"] == "user":
                turns += 1
            if row["role"] in ("user", "assistant", "tool"):
                estimated += estimate_tokens(row.get("text", ""))
        level = "high" if estimated >= 60000 or turns >= 18 else "medium" if estimated >= 30000 or turns >= 9 else "low"
        return {"level": level, "estimated_tokens": estimated, "turns": turns}

    def phase(self, bridge):
        if bridge.stopped:
            return "error" if self.error else "stopped"
        if self.activity == "waiting_user":
            return "waiting_user"
        if bridge.turn:
            if bridge.turn.reply is not None:
                return "returning"
            return "approval" if bridge.turn.preview else "running"
        if self.outbound:
            return "sending"
        if self.handshake:
            return "connecting"
        if self.opening_pending:
            return "sending"
        if self.question_id or self.external_tool or self.activity == "generating":
            return "generating"
        return "ready"

    def send(self, bridge, key, text, after_message=None, *, wire_text=None):
        key = _id(key)
        digest = hashlib.sha256(_text(text, 32 * 1024)).digest()
        if wire_text is not None:
            _text(wire_text, 128 * 1024)
        if key in self.sent:
            if self.sent[key] != digest:
                raise RequestError(409, "同一消息 ID 的内容已改变。")
            return {"ok": True, "id": key}
        if after_message is not None:
            _id(after_message)
            latest = self.messages[-1] if self.messages else None
            if not latest or latest["role"] != "assistant" or latest["id"] != after_message:
                raise RequestError(409, "原聊天已进入其他轮次，请核对最新回复。")
        if self.phase(bridge) != "ready" or key in self.answers or key in bridge.seen:
            raise RequestError(409, "上一轮仍在处理，或消息 ID 已经使用。")
        if len(self.sent) >= MAX_IDS or len(self.answers) >= MAX_IDS:
            raise RequestError(429, "会话已达到消息上限，请重新连接。")
        self.sent[key] = digest
        if self.first_goal is None:
            self.first_goal = text
        self.question_id = key
        self.outbound = {"id": key, "text": text if wire_text is None else wire_text}
        self._append("user", text, state="queued")
        return {"ok": True, "id": key}

    def delivered(self, key):
        key = _id(key)
        if key not in self.sent:
            raise RequestError(409, "发送回执与本次会话不匹配。")
        if ((self.opening_pending and key == self.question_id)
                or (self.outbound and self.outbound["id"] == key)):
            self.opening_pending = False
            self.outbound = None
            self._clear_activity()
            # A queued question is always the latest user message.
            for row in reversed(self.messages):
                if row["role"] == "user":
                    row["state"] = "sent"
                    self._size_row(row)
                    break
            self.revision += 1
        return {"ok": True, "id": key}

    def _clear_activity(self):
        self.activity, self.activity_id, self.draft = "idle", None, ""

    def set_activity(self, state, key, text, bridge):
        if state not in ("idle", "generating", "waiting_user"):
            raise RequestError(400, "未知的聊天活动状态。")
        if key is not None:
            _id(key)
            if key in self.answers or key in bridge.seen:
                return {"ok": True}
            if self.question_id and key != self.question_id:
                raise RequestError(409, "活动状态与当前问题不匹配。")
        if text is not None:
            _text(text, MAX_ANSWER, allow_empty=True)
        if state == "generating" and (self.outbound or bridge.turn):
            # Stale streaming events cannot replace delivery or an approval.
            return {"ok": True}
        next_key = None if state == "idle" else key
        if state == "idle":
            draft = ""
        elif text is None and (state, next_key) == (self.activity, self.activity_id):
            draft = self.draft
        else:
            draft = _clip(text or "", MAX_DRAFT)[0]
        if (self.activity, self.activity_id, self.draft) != (state, next_key, draft):
            self.activity, self.activity_id, self.draft = state, next_key, draft
            self.revision += 1
        return {"ok": True}

    def answer(self, bridge, key, text, *, diagnostic=None):
        key = _id(key)
        digest = hashlib.sha256(request_bytes(text) if diagnostic else _text(text, MAX_ANSWER)).digest()
        if key in self.answers:
            if self.answers[key] != digest:
                raise RequestError(409, "同一回复 ID 的内容已改变。")
            return {"ok": True, "id": key}
        if key in bridge.seen:
            raise RequestError(409, "这个消息 ID 已用于工具请求。")
        if self.outbound or bridge.turn or (self.question_id and self.question_id != key):
            raise RequestError(409, "这条回复与当前正在处理的消息不匹配。")
        if not self.question_id and self.activity_id and self.activity_id != key:
            raise RequestError(409, "这条回复与当前生成的消息不匹配。")
        if len(self.answers) >= MAX_IDS:
            raise RequestError(429, "会话已达到消息上限，请重新连接。")
        if self.opening_pending:
            self.delivered(key)
        self.answers[key] = digest
        if not self.handshake or diagnostic:
            shown, clipped = _clip(text, MAX_DISPLAY)
            fields = self._diagnostic_fields(diagnostic) if diagnostic else {}
            row = self._append("assistant", shown, text_truncated=clipped, **fields)
            if clipped:
                self.latest_full_answer = (row["id"], text)
        self.question_id = None
        self.handshake = self.external_tool = False
        self._clear_activity()
        self.revision += 1
        return {"ok": True, "id": key}

    def export_text(self, key):
        key = _id(key)
        for row in self.messages:
            if row["id"] == key and (row["role"] == "assistant" or "raw_request" in row):
                if "raw_request" in row and not row["raw_truncated"]:
                    return row["raw_request"]
                if row["role"] == "assistant" and not row["text_truncated"]:
                    return row["text"]
                if self.latest_full_answer and self.latest_full_answer[0] == key:
                    return self.latest_full_answer[1]
                raise RequestError(409, "这条历史回答只保留了预览，请从 Gemini 原聊天导出全文。")
        raise RequestError(409, "找不到这条已完成的回答，请核对当前会话。")

    @staticmethod
    def _diagnostic_fields(diagnostic):
        return {diagnostic["kind"]: diagnostic["error"], "tool_name": diagnostic.get("tool", "command")}

    def record_rejected_request(self, row, text, diagnostic):
        shown, clipped = _clip(text, MAX_DISPLAY)
        row.update(self._diagnostic_fields(diagnostic), raw_request=shown, raw_truncated=clipped)
        if clipped:
            self.latest_full_answer = (row["id"], text)
        self._size_row(row)

    def begin_tool(self, tool):
        if self.opening_pending:
            self.delivered(self.question_id)
        self._clear_activity()
        self.external_tool = True
        self.handshake = False
        name = tool[:64]
        return self._append("tool", name, tool=name, title=name, state="running",
                            detail="", result="")

    def tool(self, row, state, *, title=None, detail=None, preview_id=None, delivery=None):
        row["state"] = state
        if title is not None:
            row["text"] = row["title"] = title[:1024]
        if detail is not None:
            row["detail"], row["detail_truncated"] = _clip(detail, 8 * 1024)
        if delivery is not None:
            row["delivery"] = delivery
        if preview_id:
            row["preview_id"] = preview_id
        else:
            row.pop("preview_id", None)
        self._size_row(row)

    def finish_tool(self, row, state, title, result, reply, *, delivery="pending"):
        row["result"], row["result_truncated"] = _history_result(result, reply)
        self.tool(row, state, title=title, delivery=delivery)

    def ack_tool(self, row):
        self._clear_activity()
        self.tool(row, row["state"], delivery="delivered")

    def stop(self, reason, turn):
        if turn:
            # A batch turn carries one row per item; all of them stop together.
            rows = turn.entries if turn.entries else ([turn.entry] if turn.entry else [])
            for row in rows:
                state = row["state"] if turn.reply is not None else "stopped"
                self.tool(row, state, delivery="unconfirmed" if turn.reply is not None else "undelivered")
        if self.outbound or self.opening_pending:
            for row in reversed(self.messages):
                if row["role"] == "user":
                    row["state"] = "unconfirmed"
                    self._size_row(row)
                    break
        self.outbound = self.question_id = None
        self.handshake = self.external_tool = self.opening_pending = False
        self._clear_activity()
        self.error = reason or None
        self._append("system", reason or "已停止连接。", state="error" if reason else "stopped")

    def history(self, bridge):
        state = self.phase(bridge)
        return {"bridge": {"id": bridge.id, "kind": bridge.kind, "stopped": bridge.stopped},
                "state": state, "can_send": state == "ready", "revision": self.revision,
                "messages": [dict(row) for row in self.messages],
                "draft": "" if self.handshake and self.activity != "waiting_user" else self.draft,
                "truncated": self.truncated, "error": self.error}

    def continue_note(self, package):
        """One system row when a new chat resumes a handoff package."""
        goals = package.get("context", {}).get("user_goals", [])
        if goals and not self.first_goal:
            self.first_goal = goals[0]
        next_goal = package["context"].get("next_goal")
        self._append("system", "已续接上一场项目会话。" + ("下一步：" + next_goal if next_goal else ""))

    def resume(self, message="已接回 Gemini App 原聊天。工作台将从下一条新消息继续同步。"):
        # stop() has already closed pending deliveries and approvals. Message
        # rows and exportable text belong to the transcript across connections.
        self.error = None
        self.sent.clear()
        self.answers.clear()
        self._append("system", message, state="resumed")
