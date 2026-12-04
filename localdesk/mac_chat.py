"""Exchange chat text with a single Gemini Mac window via macOS accessibility."""
import hashlib
import re
import secrets
import sys
import time

from .mac_ax import MacAX
from .protocol import parse_bridge_request


_RESPONSE_TEXT_BUTTONS = {"copy-button-copy-button", "code-widget-copy"}


def _descendants(node, containers):
    yield node
    if node.text("AXRole") in containers:
        for child in node.children:
            yield from _descendants(child, containers)


def _composer(window):
    containers = {"AXWindow", "AXSplitGroup", "AXGroup", "AXScrollArea"}
    editors = [node for node in _descendants(window, containers)
               if node.text("AXRole") == "AXTextArea"]
    if len(editors) != 1:
        raise ValueError("请在 Gemini 的标准主窗口打开普通聊天，关闭弹窗和迷你对话，再连接。")
    editor = editors[0]
    scroll = editor.get("AXParent")
    pane = scroll.get("AXParent") if scroll else None
    if not pane or not any(b.text("AXIdentifier") == "tab_stop_model_selector" for b in pane.children):
        raise ValueError("无法识别 Gemini 聊天输入区域，请打开普通聊天。")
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


def _passive_tail(row, footer_labels):
    """Only the native blank cell and known disclaimer are idle after a completed reply."""
    children = row.children
    if len(children) != 1 or children[0].text("AXRole") != "AXCell":
        return False
    cell = children[0]
    if not cell.children:
        return not any(cell.text(key) for key in ("AXDescription", "AXValue", "AXTitle"))
    node = cell
    for _ in range(2):
        children = node.children
        if len(children) != 1 or children[0].text("AXRole") != "AXGroup":
            return False
        node = children[0]
    return not node.children and (node.text("AXDescription") or node.text("AXValue")) in footer_labels


def _turns(pane, *, verify_first=None, footer_labels=()):
    """Read the conversation in table order, without visiting sidebar history."""
    turns = []
    fragments = []
    unconfirmed_tail = False
    for row in _rows(pane):
        parts, headings = [], []
        complete = model_content = False

        def visit(node):
            nonlocal complete, model_content
            role = node.text("AXRole")
            if role == "AXTable":
                model_content = True
                parts.append(_table_text(node))
                return
            if role == "AXButton" and node.text("AXIdentifier") in _RESPONSE_TEXT_BUTTONS:
                model_content = True
            if role in {"AXRow", "AXCell", "AXGroup", "AXScrollArea"}:
                children = node.children
                if role == "AXGroup" and any(c.text("AXIdentifier") == "copy-button" and c.text("AXRole") == "AXButton"
                                             for c in children):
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
        elif verify_first and turns and not _passive_tail(row, footer_labels):
            unconfirmed_tail = True
        elif verify_first and not turns and not _passive_tail(row, footer_labels):
            raise ValueError("无法确认原聊天的首条消息，请打开原聊天并等待内容加载后重试。")
        if verify_first and len(turns) == 1:
            # Stop before visiting the rest of a mistakenly selected conversation.
            verify_first(turns)
    if verify_first and unconfirmed_tail:
        raise ValueError("原聊天末尾还有未确认的内容，请等回答完整显示后重试。")
    return turns


def _signature(turns, end=None):
    """Identify even two identical replies to two consecutive identical questions."""
    count = len(turns) if end is None else end
    pair = turns[max(0, count - 2):count]
    return (count, hashlib.sha256(repr(pair).encode("utf-8")).digest())


class MacChat:
    settle_seconds = 0.8

    def __init__(self):
        self.ax = self.window = None
        self.marker = None
        self.last = self.candidate = None
        self.posted_user = None
        self.awaiting_reply = False
        self.since = 0.0

    def _view(self, *, require_idle=False):
        if not self.window:
            raise ValueError("Mac App 会话尚未连接。")
        current = self.ax.app.get("AXMainWindow")
        if not self.window.same(current) or self.window.get("AXMinimized") is True:
            raise ValueError("已绑定的 Gemini 主窗口已更换、关闭或最小化，请恢复后重新连接。")
        if current.get("AXSheets"):
            raise ValueError("Gemini 有待处理的弹窗，请关闭后重新连接。")
        editor, pane = _composer(current)
        if require_idle:
            return editor, pane, _turns(pane, verify_first=self._bound, footer_labels=self.ax.footer_labels)
        return editor, pane, _turns(pane)

    def _bound(self, turns):
        if not turns or turns[0][0] != "user" or not turns[0][1].startswith(self.marker + "\n"):
            raise ValueError("无法识别绑定的 Gemini 聊天或可见历史已改变，请打开上次连接的原聊天后重试。")

    def _post(self, text, baseline, *, initial):
        # Check both the pre-fill snapshot and the snapshot immediately before pressing Send.
        editor, pane, turns = self._view()
        if initial and any(_rows(pane)):
            raise ValueError("请先在 Gemini 主窗口新建空白聊天。")
        if not initial:
            self._bound(turns)
        if turns != baseline or editor.get("AXValue") != "":
            raise ValueError("聊天记录已变化或输入框已有草稿，请检查 Gemini 后重新连接。")
        _check_composer(pane, self.ax.attachment_labels, empty=True)
        editor.set_text(text)
        deadline = time.monotonic() + 2
        while True:
            checked, pane, turns = self._view()
            if (not checked.same(editor) or checked.get("AXValue") != text or turns != baseline
                    or (initial and any(_rows(pane)))):
                raise ValueError("聊天或草稿在发送前发生变化，已暂停。请检查 Gemini 草稿。")
            _check_composer(pane, self.ax.attachment_labels, empty=False)
            send = [b for b in pane.children if b.text("AXIdentifier") == "send_button"]
            if len(send) == 1 and send[0].get("AXEnabled") is True:
                send[0].press()
                break
            if time.monotonic() >= deadline:
                raise ValueError("未找到可用的发送按钮，请在 Gemini 检查草稿后重新连接。")
            time.sleep(0.1)

        deadline = time.monotonic() + 8
        while True:
            _, _, turns = self._view()
            if turns[:len(baseline)] != baseline:
                raise ValueError("发送时聊天发生变化。请检查 Gemini 中最后一条消息，再重新连接。")
            posted = turns[len(baseline):]
            if posted:
                if posted[0] != ("user", text):
                    raise ValueError("Gemini 中显示的已发送消息与预期不同，自动连接已停止。")
                self.posted_user = _signature(turns, len(baseline) + 1)
                return
            if time.monotonic() >= deadline:
                raise ValueError("未能确认 Gemini 收到消息。请核对聊天记录，再从新聊天重新连接。")
            time.sleep(0.15)

    def _open_window(self, target):
        if sys.platform != "darwin":
            raise ValueError("Mac App 自动连接需要 macOS。")
        self.ax = MacAX()
        self.window = self.ax.app.get("AXMainWindow")
        if self.window is None or self.window.text("AXRole") != "AXWindow":
            raise ValueError(f"未找到可操作的 Gemini 主窗口。请解锁 Mac，并在 Gemini App 主窗口打开{target}后重试。")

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
        self.stop()
        if not isinstance(marker, str) or not re.fullmatch(r"\[Local Desk [0-9a-f]{20}\]", marker):
            raise ValueError("没有有效的原聊天标记，请重新建立连接。")
        try:
            self._open_window("上次连接的原聊天")
            self.marker = marker

            def baseline():
                _, pane, turns = self._view(require_idle=True)
                self._bound(turns)
                if len(turns) < 2 or turns[-2][0] != "user" or turns[-1][0] != "assistant":
                    raise ValueError("无法确认原聊天的最后一组问答，请等回答完成后重试。")
                _check_composer(pane, self.ax.attachment_labels, empty=False, require_idle=True, stop_labels=self.ax.stop_labels)
                return turns

            observed = baseline()
            time.sleep(self.settle_seconds)
            if observed != baseline():
                raise ValueError("原聊天仍在变化，请等回答稳定后重试。")
            self.last = _signature(observed)
        except Exception:
            self.stop()
            raise

    def poll(self):
        _, _, turns = self._view()
        self._bound(turns)
        consumed = self.last[0] if self.last else 0
        if self.last and (len(turns) < consumed or self.last != _signature(turns, consumed)):
            raise ValueError("原聊天中已接收的轮次发生变化，请核对后重新连接。")
        self.awaiting_reply = len(turns) > consumed
        if not self.awaiting_reply:
            self.candidate = None
            return None
        # The next assistant row belongs to the *next* user, not necessarily
        # the latest user in the window. A local question/result has a verified
        # posted-row anchor; native questions are consumed in transcript order.
        if turns[consumed][0] != "user" or (self.posted_user is not None
                and self.posted_user != _signature(turns, consumed + 1)):
            raise ValueError("无法核对当前问题对应的原聊天轮次，请重新连接。")
        index = consumed + 1
        if len(turns) <= index or turns[index][0] != "assistant" or not turns[index][1]:
            if any(role == "assistant" for role, _ in turns[index + 1:]):
                raise ValueError("原聊天已进入其他问题，无法确认上一问的回答。请核对后重新连接。")
            self.candidate = None
            return None
        text = turns[index][1]
        signature = _signature(turns, index + 1)
        # Gemini has exposed Copy response; wait for its final AX tree to settle as well.
        if self.candidate != signature:
            self.candidate, self.since = signature, time.monotonic()
        elif time.monotonic() - self.since >= self.settle_seconds:
            self.awaiting_reply = len(turns) > index + 1
            if self.awaiting_reply:
                try:
                    parse_bridge_request(text)
                except ValueError:
                    pass  # Completed prose can still be attributed to its original question.
                else:
                    raise ValueError("原聊天已进入下一轮，先前的工具请求已失效。请核对后重新连接。")
            self.last = signature
            self.posted_user = None
            return text
        return None

    def check_tool_turn(self):
        _, _, turns = self._view()
        self._bound(turns)
        if self.last != _signature(turns):
            raise ValueError("原聊天轮次已改变，工具请求已失效。请核对后重新连接。")

    def send(self, text, *, wait_for_draft=False):
        editor, _, turns = self._view()
        self._bound(turns)
        if not self.last or self.last != _signature(turns):
            raise ValueError("Gemini 已进入其他轮次。请核对聊天和工作区，再从新聊天重新连接。")
        if wait_for_draft and editor.get("AXValue") != "":
            return False
        self._post(text.replace("\r\n", "\n").replace("\r", "\n"), turns, initial=False)
        self.candidate = None
        return True

    def stop(self):
        self.ax = self.window = self.marker = self.last = self.candidate = None
        self.posted_user = None
        self.awaiting_reply = False
