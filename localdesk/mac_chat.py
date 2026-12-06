"""Exchange chat text with a single Gemini Mac window via macOS accessibility."""
import hashlib
import json
import re
import secrets
import sys
import time

from .mac_ax import MacAX, MacBridgeError
from .protocol import (COMMAND_MARKER, _message_text, tool_fingerprint, decode,
                       parse_bridge_request, result_tool_fingerprints)


_RESPONSE_TEXT_BUTTONS = {
    "copy-button-copy-button", "code-widget-copy",
    "code-widget-download-button-code-widget-download-button-code-widget-copy-button-code-widget-copy-button",
}


def _descendants(node, containers):
    yield node
    if node.text("AXRole") in containers:
        for child in node.children:
            yield from _descendants(child, containers)


class _ComposerUnavailable(MacBridgeError):
    """SwiftUI can temporarily detach the editor or its parent during a redraw."""

    def __init__(self, message):
        super().__init__("composer_unavailable", message)


class _ContentUnavailable(ValueError):
    """The bound window does not currently expose the full acknowledged exchange."""


def _composer(window):
    containers = {"AXWindow", "AXSplitGroup", "AXGroup", "AXScrollArea"}
    editors = [node for node in _descendants(window, containers)
               if node.text("AXRole") == "AXTextArea"]
    if not editors:
        raise _ComposerUnavailable("未找到 Gemini 聊天输入区域。请在主窗口打开普通聊天后重试。")
    if len(editors) > 1:
        raise MacBridgeError("composer_unavailable", "请在 Gemini 的标准主窗口打开普通聊天，关闭弹窗和迷你对话，再连接。")
    editor = editors[0]
    scroll = editor.get("AXParent")
    pane = scroll.get("AXParent") if scroll else None
    if not pane or not any(b.text("AXIdentifier") == "tab_stop_model_selector" for b in pane.children):
        raise _ComposerUnavailable("无法识别 Gemini 聊天输入区域，请打开普通聊天。")
    return editor, pane


def _rows(pane):
    def transcript_rows(node):
        role = node.text("AXRole")
        if role == "AXRow":
            yield node
        elif role in {"AXScrollArea", "AXTable", "AXGroup"}:
            rows = node.get("AXRows") if role == "AXTable" else None
            for child in rows or node.children:
                yield from transcript_rows(child)

    for scroll in pane.children:
        if scroll.text("AXRole") == "AXScrollArea":
            yield from transcript_rows(scroll)


def _check_composer(pane, labels, *, empty, require_idle=False, stop_labels=()):
    """Ignore past turns while checking the composer, current mode and upload chips."""
    containers = {"AXGroup", "AXScrollArea", "AXList", "AXRadioGroup", "AXTabGroup", "AXToolbar"}
    for node in _descendants(pane, containers):
        ident = node.text("AXIdentifier").lower()
        if require_idle and node.text("AXRole") == "AXProgressIndicator":
            raise ValueError("Gemini 仍在加载，请等回答完整显示后重试。")
        if require_idle and node.text("AXRole") == "AXButton" and node.get("AXEnabled") is not False:
            if ident in {"stop_button", "stop-response", "stop_response_button", "stop_generation_button"} or any(
                    node.text(key).casefold() in stop_labels
                    for key in ("AXDescription", "AXTitle", "AXHelp")):
                raise ValueError("Gemini 仍在生成回答，请等回答完成后重试。")
        if ident == "chat-input-mode-assign" and (node.get("AXSelected") or node.get("AXValue") == 1):
            raise ValueError("请在 Gemini 切换到普通聊天后重新连接。")
        if (empty and ident == "send_button" and node.get("AXEnabled") is not False) or any(word in ident for word in
                ("removeattachment", "remove_attachment", "attachment_chip", "attachment-chip")):
            raise ValueError("输入区已有附件、草稿或待上传内容。请检查并自行处理后重新连接。")
        if node.text("AXRole") in {"AXButton", "AXGroup", "AXStaticText", "AXImage"}:
            if any(node.text(key) in labels for key in ("AXDescription", "AXTitle", "AXHelp")):
                raise ValueError("Gemini 草稿带有附件，请自行处理附件后重新连接。")


def _table_text(table):
    """Render nested answer rows once, without reading the duplicate AXColumn view."""
    rows = table.get("AXRows") or [child for child in table.children if child.text("AXRole") == "AXRow"]

    def cell_text(node):
        role = node.text("AXRole")
        if role in {"AXCell", "AXGroup", "AXColumnHeader", "AXRowHeader"}:
            parts = [cell_text(child) for child in node.children]
            if any(parts):
                return " ".join(part for part in parts if part)
        return node.text("AXDescription") or node.text("AXValue") or node.text("AXTitle")

    values = []
    for row in rows:
        cells = [child for child in row.children if child.text("AXRole") in {"AXCell", "AXRowHeader", "AXColumnHeader"}]
        if cells:
            values.append([re.sub(r"(\\*)\|", lambda m: m[1] * 2 + r"\|", cell_text(c).replace("\n", " "))
                           for c in cells])
    if not values:
        return "[表格]"
    width = max(map(len, values))
    values.insert(1, ["---"] * width)
    return "\n".join("| " + " | ".join(row + [""] * (width - len(row))) + " |" for row in values)


def _table_source(node):
    """Newer Gemini views keep Markdown on a group and flatten its child table."""
    if node.text("AXRole") != "AXGroup":
        return ""
    source = node.text("AXDescription")
    lines = source.splitlines()
    for index, line in enumerate(lines):
        if not index or "|" not in line or "|" not in lines[index - 1]:
            continue
        cells = line.strip().strip("|").split("|")
        if cells and all(re.fullmatch(r"\s*:?-{3,}:?\s*", cell) for cell in cells):
            # A user bubble can expose the same Markdown on its heading and
            # enclosing group. It must still be classified as a user turn.
            if any(child.text("AXRole") == "AXHeading" and
                   (child.text("AXDescription") or child.text("AXValue")) == source
                   for child in _descendants(node, {"AXGroup", "AXCell", "AXScrollArea"})):
                return ""
            return source
    return ""


def _response_actions(children):
    """Table-copy and response-copy share an identifier in the native app."""
    buttons = [child for child in children if child.text("AXRole") == "AXButton"]
    has_feedback = any(child.text("AXIdentifier") in {
        "thumb-up-unselected", "thumb-down-unselected",
        "thumb-up-selected", "thumb-down-selected",
    } for child in buttons)
    for child in buttons:
        if child.text("AXIdentifier") == "copy-button":
            label = (child.text("AXDescription") or child.text("AXTitle") or child.text("AXHelp")).casefold()
            if has_feedback or not label or label in {"copy response", "复制回答", "複製回答", "复制回复", "複製回覆"}:
                return True
    return False


def _passive_tail(row, footer_labels):
    """Only the native blank cell and known disclaimer are idle after a completed reply."""
    def texts(node):
        values = (node.text(key) for key in ("AXDescription", "AXValue", "AXTitle"))
        return {" ".join(value.split()) for value in values if value.strip()}

    children = row.children
    if len(children) != 1 or children[0].text("AXRole") != "AXCell":
        return False
    cell = children[0]
    seen = texts(row) | texts(cell)
    if not cell.children:
        return not seen
    node = cell
    for _ in range(2):
        children = node.children
        if len(children) != 1 or children[0].text("AXRole") != "AXGroup":
            return False
        node = children[0]
        leaf_text = texts(node)
        seen.update(leaf_text)
    return not node.children and bool(leaf_text) and len(seen) == 1 and seen.issubset(footer_labels)


def _turns(pane, *, verify_first=None, require_idle=False, footer_labels=()):
    """Read the conversation in table order, without visiting sidebar history."""
    turns = []
    fragments = []
    content_controls = {}
    unconfirmed_tail = False
    for row in _rows(pane):
        if not fragments:
            content_controls.clear()
        parts, headings = [], []
        complete = model_content = False

        def visit(node, *, source_only=False):
            nonlocal complete, model_content
            role = node.text("AXRole")
            source = "" if source_only else _table_source(node)
            if source:
                model_content = True
                parts.append(source)
                # Only inspect controls below the authoritative source. Reading
                # child text as well duplicates prose and loses table columns.
                source_only = True
            if source_only:
                if role in {"AXRow", "AXCell", "AXGroup", "AXScrollArea", "AXTable"}:
                    children = node.children
                    if role == "AXGroup" and _response_actions(children):
                        complete = True
                    for child in children:
                        visit(child, source_only=True)
                return
            if role == "AXTable":
                model_content = True
                parts.append(_table_text(node))
                return
            if role == "AXButton" and node.text("AXIdentifier") in _RESPONSE_TEXT_BUTTONS:
                model_content = True
                value = node.text("AXDescription") or node.text("AXValue")
                # Two AX containers can refer to the same native content button.
                # Different buttons with identical JSON still represent two blocks.
                controls = content_controls.setdefault(value, [])
                if not any(node.same(previous) for previous in controls):
                    controls.append(node)
                    parts.append(value or "[非文本内容]")
                return
            if role in {"AXRow", "AXCell", "AXGroup", "AXScrollArea"}:
                children = node.children
                if role == "AXGroup" and _response_actions(children):
                    complete = True
                    # The real action bar contains buttons only. If Gemini places
                    # it beside the answer in the same group, keep the answer.
                    children = [c for c in children if c.text("AXRole") != "AXButton"
                                or c.text("AXIdentifier") in _RESPONSE_TEXT_BUTTONS]
                    if not children:
                        return
                for child in children:
                    visit(child)
                if children:
                    return
            value = node.text("AXDescription") or node.text("AXValue")
            if role == "AXHeading":
                headings.append(value)
            # Preserve accompanying prose and headings, even next to a code block.
            # An unlabeled non-text item makes this unsuitable as a strict JSON call.
            if value or role not in {"AXRow", "AXCell", "AXGroup"}:
                parts.append(value or "[非文本内容]")

        visit(row)
        if complete:
            text = "\n".join(fragments + parts)
            turns.append(("assistant", text if text.strip() else "[非文本内容]"))
            fragments.clear()
            unconfirmed_tail = False
        elif headings and not model_content:
            # A native user bubble exposes its question as a heading. Additional
            # unrecognised items (e.g. attachments) are not proof of a model reply.
            turns.append(("user", "\n".join(headings)))
            fragments.clear()
            unconfirmed_tail = False
        elif turns and turns[-1][0] == "user":
            # Some views split one answer into content rows and an action row.
            # Keep content provisional until the action bar has actually appeared.
            fragments.extend(parts)
        elif require_idle and turns and not _passive_tail(row, footer_labels):
            unconfirmed_tail = True
        elif verify_first and not turns and not _passive_tail(row, footer_labels):
            raise ValueError("无法确认原聊天的首条消息，请打开原聊天并等待内容加载后重试。")
        if verify_first and len(turns) == 1:
            # Stop before visiting the rest of a mistakenly selected conversation.
            verify_first(turns)
    if require_idle and unconfirmed_tail:
        raise ValueError("原聊天末尾还有未确认的内容，请等回答完整显示后重试。")
    return turns


def _is_result_envelope(obj):
    if not isinstance(obj, dict):
        return False
    if set(obj) == {"result"} and isinstance(obj["result"], dict):
        return True
    if set(obj) == {"results"} and isinstance(obj["results"], list) and obj["results"]:
        return all(isinstance(item, dict) and set(item) == {"result"} and isinstance(item["result"], dict)
                   for item in obj["results"])
    return False


def _turn_key(turn):
    """Match the same structured exchange across Markdown and AX layout redraws."""
    role, raw = turn
    if not raw.lstrip().startswith(("{", "[", "```", COMMAND_MARKER)):
        return turn
    try:
        if role == "assistant":
            obj = parse_bridge_request(raw)
        else:
            obj = decode(_message_text(raw))
            if not _is_result_envelope(obj):
                return turn
        # Tool identifiers, sizes and offsets are integers. For floating-point
        # values retain the exact spelling: decoding can round distinct literals.
        stack = [obj]
        while stack:
            value = stack.pop()
            if isinstance(value, float):
                return turn
            if isinstance(value, dict):
                stack.extend(value.values())
            elif isinstance(value, (list, tuple)):
                stack.extend(value)
        text = json.dumps(obj, sort_keys=True, separators=(",", ":"))
    except (ValueError, RecursionError):
        return turn
    return role, text


def _signature(turns, end=None):
    """Identify even two identical replies to two consecutive identical questions."""
    count = len(turns) if end is None else end
    pair = [_turn_key(row) for row in turns[max(0, count - 2):count]]
    return (count, hashlib.sha256(repr(pair).encode("utf-8")).digest())


def _object_placeholder(text):
    return "\ufffc" in text and not text.replace("\ufffc", "").strip()


def _quotes_posted_result(user_text, reply):
    """Check a backlog reply against the result posted to its own native user row."""
    cleaned = _message_text(user_text)
    if not cleaned.startswith("{"):
        return False
    try:
        envelope = decode(cleaned)
    except ValueError:
        return False
    if not _is_result_envelope(envelope):
        return False
    payload = envelope["result"] if "result" in envelope else envelope
    return tool_fingerprint(reply) in result_tool_fingerprints(payload)


def _stable_history(first, second):
    """Older completed code widgets may temporarily expose just their attachment character."""
    if len(first) != len(second):
        return False
    for index, (left, right) in enumerate(zip(first, second)):
        role, a = left
        if role != right[0]:
            return False
        b = right[1]
        if index < len(first) - 2:
            a, b = a.strip(), b.strip()
            if role == "assistant" and _object_placeholder(a) != _object_placeholder(b):
                readable = b if _object_placeholder(a) else a
                if readable and readable not in {"[非文本内容]", "[表格]"}:
                    continue
        if a != b and _turn_key((role, a)) != _turn_key((role, b)):
            return False
    return True


def _pair_marker(prompt, reply):
    # The Mac AX copy button may add a layout newline around the acknowledgement.
    return "pair:" + hashlib.sha256(repr((prompt, reply.strip())).encode("utf-8")).hexdigest()


def _matching_ends(turns, rows):
    def matches(turn, key):
        return turn == key or (turn[0] == key[0] and key[1].startswith("{") and _turn_key(turn) == key)

    return (start + len(rows) for start in range(len(turns) - len(rows) + 1)
            if all(matches(turns[start + i], key) for i, key in enumerate(rows)))


def _unique_end(turns, rows):
    """A missing receipt may reappear. Two complete receipts are already ambiguous."""
    ends = _matching_ends(turns, rows)
    first = next(ends, None)
    if next(ends, None) is not None:
        raise MacBridgeError("chat_receipt_unavailable", "无法唯一核对原聊天中已发送的问答：发现重复的完整记录，请核对后重新连接。")
    return first


class MacChat:
    settle_seconds = 0.8
    receipt_timeout = 2.0

    def __init__(self):
        self.ax = self.window = None
        self.marker = None
        self.last = self.candidate = None
        self.posted_user = None
        self.receipt_rows = None
        self.receipt_deadline = None
        self.awaiting_reply = False
        self.since = 0.0

    def _view(self, *, require_idle=False):
        if not self.window:
            raise MacBridgeError("window_unavailable", "Mac App 会话尚未连接。")
        current = self.ax.app.get("AXMainWindow")
        if not self.window.same(current) or self.window.get("AXMinimized") is True:
            raise MacBridgeError("window_changed", "已绑定的 Gemini 主窗口已更换、关闭或最小化，请恢复后重新连接。")
        if current.get("AXSheets"):
            raise MacBridgeError("window_unavailable", "Gemini 有待处理的弹窗，请关闭后重新连接。")
        editor, pane = _composer(current)
        if require_idle:
            first = None if self.marker.startswith("pair:") else self._bound
            return editor, pane, _turns(pane, verify_first=first, require_idle=True, footer_labels=self.ax.footer_labels)
        return editor, pane, _turns(pane)

    def _bound(self, turns):
        if self.marker.startswith("pair:"):
            starts = [i for i in range(len(turns) - 1)
                      if turns[i][0] == "user" and turns[i + 1][0] == "assistant"
                      and _pair_marker(turns[i][1], turns[i + 1][1]) == self.marker]
            if len(starts) != 1:
                raise MacBridgeError("turn_changed", "无法唯一核对配对问答。请打开原聊天，让配对问答可见，或重新配对。")
            # Ax may virtualize or restore arbitrary old messages above this exchange.
            scoped = turns[starts[0]:]
            scoped[1] = ("assistant", scoped[1][1].strip())
            return scoped
        if not turns or turns[0][0] != "user" or not turns[0][1].startswith(self.marker + "\n"):
            raise MacBridgeError("turn_changed", "无法识别绑定的 Gemini 聊天或可见历史已改变，请打开上次连接的原聊天后重试。")
        return turns

    def _post(self, text, baseline, *, initial):
        # Use the verified prior question/answer and the new user bubble as the
        # receipt. SwiftUI can temporarily collapse or redraw much older rows.
        anchor = [_turn_key(row) for row in baseline[-2:]]
        outgoing = _turn_key(("user", text))
        unique = bool(anchor) and next(_matching_ends(baseline, anchor), None) == len(baseline)

        def boundary(turns):
            if initial:
                return 0
            if unique:
                return _unique_end(turns, anchor)
            # Identical old exchanges cannot safely move the cursor during a redraw.
            return len(baseline) if turns[:len(baseline)] == baseline else None

        view = self._view if initial else self._ready_view
        editor, pane, turns = view()
        if initial and any(_rows(pane)):
            raise ValueError("请先在 Gemini 主窗口新建空白聊天。")
        if boundary(turns) != len(turns) or editor.get("AXValue") != "":
            raise MacBridgeError("send_failed", "聊天记录已变化或输入框已有草稿，请检查 Gemini 后重新连接。")
        _check_composer(pane, self.ax.attachment_labels, empty=True)
        editor.set_text(text)
        deadline = time.monotonic() + 2
        while True:
            checked, pane, turns = view()
            if (not checked.same(editor) or checked.get("AXValue") != text or boundary(turns) != len(turns)
                    or (initial and any(_rows(pane)))):
                raise MacBridgeError("send_failed", "聊天或草稿在发送前发生变化，已暂停。请检查 Gemini 草稿。")
            _check_composer(pane, self.ax.attachment_labels, empty=False)
            send = [b for b in pane.children if b.text("AXIdentifier") == "send_button"]
            if len(send) == 1 and send[0].get("AXEnabled") is True:
                send[0].press()
                break
            if time.monotonic() >= deadline:
                raise MacBridgeError("send_failed", "未找到可用的发送按钮，请在 Gemini 检查草稿后重新连接。")
            time.sleep(0.1)

        deadline = time.monotonic() + 8
        seen = False
        while True:
            try:
                _, _, turns = self._view()
            except _ComposerUnavailable:
                # _view checks window identity, minimization and sheets first.
                turns = []
            if not initial and turns:
                try:
                    turns = self._bound(turns)
                except ValueError:
                    turns = []  # During re-layout the window can briefly expose no marker.
            end = boundary(turns)
            if end is not None and len(turns) > end:
                if _turn_key(turns[end]) == outgoing:
                    # A unique matching exchange can move to another index as
                    # older rows collapse between two consecutive observations.
                    if seen:
                        receipt = anchor + [outgoing]
                        if not initial:
                            if _unique_end(turns, receipt) != end + 1:
                                raise MacBridgeError("chat_receipt_unavailable", "无法唯一核对原聊天中已发送的问答，请核对后重新连接。")
                            self.last = _signature(turns, end)
                        self.posted_user = _signature(turns, end + 1)
                        self.awaiting_reply = True
                        self.receipt_rows = None if initial else receipt
                        self.receipt_deadline = None
                        return
                    seen = True
                elif turns[end][0] == "user":
                    raise MacBridgeError("send_receipt_mismatch", "Gemini 中显示的已发送消息与预期不同，自动连接已停止。")
                else:
                    seen = False
            else:
                seen = False
            # A single AX read of a long chat may use the entire wait. A first
            # match earns one confirming read; a missing or changed receipt ends it.
            if time.monotonic() >= deadline and not seen:
                raise MacBridgeError("send_receipt_timeout",
                                     "已点击发送一次，但未能确认 Gemini 收到消息。请核对原聊天最后一条消息，再重新连接。")
            time.sleep(0.15)

    def _open_window(self, target):
        if sys.platform != "darwin":
            raise ValueError("Mac App 自动连接需要 macOS。")
        self.ax = MacAX()
        self.window = self.ax.app.get("AXMainWindow")
        if self.window is None or self.window.text("AXRole") != "AXWindow":
            raise MacBridgeError("window_unavailable",
                                 f"未找到可操作的 Gemini 主窗口。请解锁 Mac，并在 Gemini App 主窗口打开{target}后重试。")

    def start(self, prompt):
        self.stop()
        try:
            self._open_window("可见的空白聊天")
            editor, pane, turns = self._view()
            if turns or any(_rows(pane)) or editor.get("AXValue") != "":
                raise ValueError("请在 Gemini 主窗口新建空白聊天后连接，当前聊天或草稿会保留。")
            self.marker = "[Local Desk " + secrets.token_hex(10) + "]"
            # AX text controls use LF; normalize multiline questions before we
            # compare the draft and the posted AX heading against the exact payload.
            prompt = prompt.replace("\r\n", "\n").replace("\r", "\n")
            self._post(self.marker + "\n" + prompt, [], initial=True)
        except Exception:
            self.stop()
            raise

    def resume(self, marker):
        """Resume at a stable completed turn, leaving the editor and all old tools alone."""
        self._reconnect(marker, pairing=False)

    def pair(self, prompt, expected_reply):
        """Verify a fresh manual pairing exchange. Never type into the native window."""
        if not all(isinstance(text, str) and text.strip() for text in (prompt, expected_reply)):
            raise ValueError("配对消息和确认短语不能为空。")
        self._reconnect(_pair_marker(prompt, expected_reply), pairing=True)

    def _reconnect(self, marker, *, pairing):
        self.stop()
        if not isinstance(marker, str) or not re.fullmatch(r"\[Local Desk [0-9a-f]{20}\]|pair:[0-9a-f]{64}", marker):
            raise ValueError("没有有效的原聊天标记，请重新建立连接。")
        try:
            self._open_window("已完成配对问答的聊天" if pairing else "上次连接的原聊天")
            self.marker = marker

            def baseline():
                _, pane, turns = self._view(require_idle=True)
                turns = self._bound(turns)
                if pairing and len(turns) != 2:
                    raise ValueError("请确认最新一组问答是本次完整的配对消息和确认短语，再重试。")
                if (len(turns) < 2 or turns[-2][0] != "user" or turns[-1][0] != "assistant"
                        or _object_placeholder(turns[-1][1])):
                    raise ValueError("无法确认原聊天的最后一组问答，请等回答完成后重试。")
                _check_composer(pane, self.ax.attachment_labels, empty=False, require_idle=True, stop_labels=self.ax.stop_labels)
                return turns

            observed = baseline()
            time.sleep(self.settle_seconds)
            confirmed = baseline()
            if not _stable_history(observed, confirmed):
                raise ValueError("原聊天仍在变化，请等回答稳定后重试。")
            self.last = _signature(confirmed)
        except Exception:
            self.stop()
            raise

    def _align_receipt(self, turns):
        if self.receipt_rows is not None:
            end = _unique_end(turns, self.receipt_rows)
            if end is None:
                # AX can omit a whole user row or truncate a long posted result.
                # Keep the previous cursor untouched until every row matches again.
                now = time.monotonic()
                if self.receipt_deadline is None:
                    self.receipt_deadline = now + self.receipt_timeout
                if now >= self.receipt_deadline:
                    raise MacBridgeError("chat_receipt_unavailable", "无法唯一核对原聊天中已发送的问答，请核对后重新连接。")
                raise _ContentUnavailable("Gemini 尚未显示完整的已发送问答。")
            self.receipt_deadline = None
            if self.posted_user is not None:
                self.posted_user = _signature(turns, end)
                end -= 1
            self.last = _signature(turns, end)

    def _ready_view(self):
        """Before validating a tool or sending, wait briefly for unreadable AX text to return."""
        deadline = None
        while True:
            editor, pane, turns = self._view()
            turns = self._bound(turns)
            try:
                self._align_receipt(turns)
            except _ContentUnavailable:
                pass  # A possible match only warrants a retry, never a send.
            else:
                if turns[-1][0] != "assistant" or not _object_placeholder(turns[-1][1]):
                    return editor, pane, turns
            if deadline is None:
                deadline = time.monotonic() + self.receipt_timeout
            if time.monotonic() >= deadline:
                raise MacBridgeError("chat_receipt_unavailable", "无法唯一核对原聊天中的完整问答。请等待内容加载后重新连接。")
            time.sleep(0.1)

    def poll(self):
        _, _, turns = self._view()
        turns = self._bound(turns)
        try:
            self._align_receipt(turns)
        except _ContentUnavailable:
            # A consumed answer can disappear temporarily even when the chat
            # is idle. Preserve the last verified activity until a new turn.
            self.candidate = None
            return None
        consumed = self.last[0] if self.last else 0
        if self.last and (len(turns) < consumed or self.last != _signature(turns, consumed)):
            if len(turns) >= consumed and turns[consumed - 1][0] == "assistant" and _object_placeholder(turns[consumed - 1][1]):
                self.candidate = None
                return None
            raise MacBridgeError("turn_changed", "原聊天中已接收的轮次发生变化，请核对后重新连接。")
        self.awaiting_reply = len(turns) > consumed
        if not self.awaiting_reply:
            self.candidate = None
            return None
        # The next assistant row belongs to the *next* user, not necessarily
        # the latest user in the window. A local question/result has a verified
        # posted-row anchor; native questions are consumed in transcript order.
        if turns[consumed][0] != "user" or (self.posted_user is not None
                and self.posted_user != _signature(turns, consumed + 1)):
            raise MacBridgeError("turn_changed", "无法核对当前问题对应的原聊天轮次，请重新连接。")
        index = consumed + 1
        if len(turns) <= index or turns[index][0] != "assistant" or not turns[index][1] or _object_placeholder(turns[index][1]):
            if any(role == "assistant" for role, _ in turns[index + 1:]):
                raise MacBridgeError("turn_changed", "原聊天已进入其他问题，无法确认上一问的回答。请核对后重新连接。")
            self.candidate = None
            return None
        text = turns[index][1]
        signature = _signature(turns, index + 1)
        # With a unique posted exchange, a change of its numeric row index
        # doesn't restart the settle timer for the same following response.
        candidate = signature[1] if self.receipt_rows and self.posted_user else signature
        # Gemini has exposed Copy response; wait for its final AX tree to settle as well.
        if self.candidate != candidate:
            self.candidate, self.since = candidate, time.monotonic()
        elif time.monotonic() - self.since >= self.settle_seconds:
            self.awaiting_reply = len(turns) > index + 1
            if self.awaiting_reply:
                try:
                    parse_bridge_request(text)
                except ValueError:
                    pass  # Completed prose can still be attributed to its original question.
                else:
                    # The model can quote a whole command that was just returned
                    # as file text or stdout. Keep that reply with its original turn.
                    if self.posted_user is None or not _quotes_posted_result(turns[consumed][1], text):
                        raise MacBridgeError("turn_changed", "原聊天已进入下一轮，先前的工具请求已失效。请核对后重新连接。")
            self.last = signature
            if self.receipt_rows and self.posted_user:
                self.receipt_rows.append(_turn_key(turns[index]))
            else:
                self.receipt_rows = None
            self.posted_user = None
            self.candidate = None
            return text
        return None

    def check_tool_turn(self):
        _, _, turns = self._ready_view()
        if self.last != _signature(turns):
            raise MacBridgeError("turn_changed", "原聊天轮次已改变，工具请求已失效。请核对后重新连接。")

    def send(self, text, *, wait_for_draft=False):
        editor, _, turns = self._ready_view()
        if not self.last or self.last != _signature(turns):
            raise MacBridgeError("turn_changed", "Gemini 已进入其他轮次。请核对原聊天和工作区，再接回或使用配对码。")
        if wait_for_draft and editor.get("AXValue") != "":
            return False
        self._post(text.replace("\r\n", "\n").replace("\r", "\n"), turns, initial=False)
        self.candidate = None
        return True

    def stop(self):
        self.ax = self.window = self.marker = self.last = self.candidate = None
        self.posted_user = None
        self.receipt_rows = None
        self.receipt_deadline = None
        self.awaiting_reply = False
