"""User-initiated workspace, history, reference and recovery actions."""

import hashlib
import json
import os
import secrets
import time
from pathlib import Path

from . import attachments, handoff
from .allowlist import Allowlist
from .chat import RequestError, _text
from .engine import Engine
from .protocol import instructions
from .relay import Bridge, Operation, Ticket, Turn
from .routes import FEATURE_SHAPES
from .workspaces import WorkspaceStore


class WorkbenchFeatures:
    def _init_workspace_features(self, state_dir):
        # Embedders/tests may omit storage. The normal CLI always enables it.
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self.workspace_store = WorkspaceStore(self.engine.root, self.state_dir) if self.state_dir else None
        if self.workspace_store:
            self.mode = self.workspace_store.mode
        self._attach_checkpoints()
        self.journal = None
        self.handoff_pending = None
        self.reverted_files = []
        self.send_cache = {}

    def _bind_journal(self, bridge, *, parent_id=None):
        if self.workspace_store:
            journal = self.workspace_store.begin_session(bridge.kind, parent_id=parent_id)
            bridge.chat.bind_journal(journal)
            self.journal = journal

    @staticmethod
    def _archive_chat(bridge):
        journal = getattr(bridge.chat, "journal", None) if bridge else None
        if journal:
            journal.archive()

    def _workspace_overview(self):
        if self.workspace_store:
            result = self.workspace_store.overview()
        else:
            root = self.engine.root
            result = {"workspaces": [{"path": str(root), "name": root.name, "current": True}],
                      "sessions": [], "warning": None}
        return {**result, "current_session": self.journal.id if self.journal else None,
                "handoff_pending": self.handoff_pending is not None}

    def _dispatch_feature(self, route, body):
        if route == "/api/workspace/switch":
            return self._switch_workspace(body["path"])
        if route == "/api/handoff/prepare":
            return self._prepare_handoff(body.get("next_goal", ""), session_id=body.get("session_id"))
        if route == "/api/workspace/suggest":
            with self.work_lock:
                engine = self.engine
            return attachments.suggest(engine, body["query"])
        if route == "/api/workspace/complete":
            return self._complete_workspace_path(body["prefix"])
        if route in ("/api/checkpoints/undo", "/api/checkpoints/undo_all"):
            with self.lifecycle_lock:
                with self.work_lock:
                    self._idle_workspace()
                    ids = ([body["id"]] if route.endswith("/undo") else
                           [item["id"] for item in reversed(self.engine.checkpoint_overview()) if not item["undone"]])
                return self._undo_checkpoints(ids)
        with self.work_lock:
            if route == "/api/workspaces":
                return self._workspace_overview()
            if route == "/api/workspaces/forget":
                if not self.workspace_store:
                    raise RequestError(404, "当前工作台未启用会话保存。")
                try:
                    forgotten = self.workspace_store.forget(body["path"])
                except ValueError as exc:
                    raise RequestError(409, str(exc)) from exc
                return {**forgotten, **self._workspace_overview()}
            if route == "/api/sessions/history":
                if not self.workspace_store:
                    raise RequestError(404, "当前工作台未启用会话保存。")
                return self.workspace_store.history(body["id"], body.get("before"))
            if route == "/api/sessions/rename":
                if not self.workspace_store:
                    raise RequestError(404, "当前工作台未启用会话保存。")
                try:
                    self.workspace_store.rename(body["id"], body["title"])
                except ValueError as exc:
                    raise RequestError(400, str(exc)) from exc
                return self._workspace_overview()
            if route == "/api/sessions/delete":
                if not self.workspace_store:
                    raise RequestError(404, "当前工作台未启用会话保存。")
                if self.journal and body["id"] == self.journal.id:
                    raise RequestError(409, "不能删除当前会话。")
                manual_journal = getattr(self.manual_bridge.chat, "journal", None) if self.manual_bridge else None
                if manual_journal and body["id"] == manual_journal.id and self.manual_bridge.turn                         and self.manual_bridge.turn.reply is None:
                    raise RequestError(409, "请先完成当前手动批量请求。")
                try:
                    self.workspace_store.delete(body["id"])
                except ValueError as exc:
                    raise RequestError(409, str(exc)) from exc
                if manual_journal and body["id"] == manual_journal.id:
                    # A completed manual bridge remains available for its local
                    # receipt. Retire its writer so a later archive cannot
                    # recreate the history file that the user just deleted.
                    manual_journal.archived = True
                return self._workspace_overview()
            if route == "/api/checkpoints":
                store = getattr(self.engine._checkpoints, "store", None)
                return {"changes": self.engine.changed_files(), "checkpoints": self.engine.checkpoint_overview(),
                        "usage": self.engine.checkpoint_usage(),
                        "storage_warning": store.warning if store else None}
            if route == "/api/handoff/preview":
                return self._handoff_summary(body.get("next_goal", ""), session_id=body.get("session_id"))
        raise RequestError(404, "未知接口。")

    def _idle_workspace(self):
        self._expire_tickets()
        if self.closing or self.active_command or self.pending:
            raise RequestError(409, "请先完成、拒绝或中止当前操作，再切换工作区或撤销。")
        if self.bridge and not self.bridge.stopped and self.bridge.chat.phase(self.bridge) != "ready":
            raise RequestError(409, "当前聊天仍在处理，请等本轮结束再继续。")
        if self.manual_bridge and self.manual_bridge.turn and self.manual_bridge.turn.reply is None:
            raise RequestError(409, "请先处理完手动批量请求。")

    def _switch_workspace(self, path):
        if not isinstance(path, str) or not path or len(path) > 4096 or "\x00" in path:
            raise RequestError(400, "请选择有效的本机项目目录。")
        root = Path(path).expanduser().resolve(strict=True)
        engine = Engine(root)
        with self.lifecycle_lock:
            # Do not queue a workspace change behind a running file operation.
            if not self.execution_lock.acquire(blocking=False):
                raise RequestError(409, "本机操作正在执行，请结束后再切换工作区。")
            try:
                with self.work_lock:
                    self._idle_workspace()
                    if root == self.engine.root:
                        return {"ok": True, "workspace": str(root)}
                    bridge = self.bridge
                if bridge and not bridge.stopped:
                    self._stop_bridge(bridge.id)
                with self.work_lock:
                    self._archive_chat(bridge)
                    self._archive_chat(self.manual_bridge)
                    self._workspace_legacy[str(self.engine.root)] = dict(self.legacy_tasks)
                    self.engine = engine
                    self.bridge = self.bridge_error = self.pairing = None
                    self.manual_bridge = None
                    self.journal = None
                    self.pending.clear()
                    self.question_receipts.clear()
                    self.send_cache.clear()
                    self.reverted_files.clear()
                    self.handoff_pending = None
                    self.last_manual_command = None
                    self.git_grant = None
                    self.legacy_tasks = dict(self._workspace_legacy.get(str(root), {}))
                    allowlist_path = None
                    self.mode = "read"
                    if self.workspace_store:
                        self.workspace_store.open_workspace(root)
                        self.mode = self.workspace_store.mode
                        key = hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()
                        allowlist_path = self.state_dir / "allowlists" / (key + ".json")
                    self.allowlist = Allowlist(allowlist_path)
                    self._attach_checkpoints()
                    self.allowlist_revision += 1
                    task_names = sorted({alias for alias, _ in self.legacy_tasks.values()})
                    self.session_info.update(workspace=str(root), tasks=task_names,
                                             prompt=instructions(task_names, manual=True))
                    return {"ok": True, "workspace": str(root), "mode": self.mode, **self._workspace_overview()}
            finally:
                self.execution_lock.release()

    def _complete_workspace_path(self, prefix):
        # Read-only directory-name completion for the switch dialog. The
        # switch itself still resolves and validates the final path.
        if not isinstance(prefix, str) or len(prefix) > 4096 or "\x00" in prefix:
            return {"completions": []}
        # Keep native separators, including Windows drive/UNC paths and a
        # trailing separator meaning "list this directory". Path() drops it.
        target = os.path.expanduser(prefix)
        if not os.path.isabs(target):
            return {"completions": []}
        separators = tuple(separator for separator in (os.path.sep, os.path.altsep) if separator)
        partial = ""
        if not target.endswith(separators):
            target, partial = os.path.split(target)
        target = os.path.normpath(target)
        try:
            entries = sorted(os.scandir(target), key=lambda entry: (os.path.normcase(entry.name), entry.name))
        except OSError:
            return {"completions": []}
        completions = []
        for entry in entries:
            if not os.path.normcase(entry.name).startswith(os.path.normcase(partial)):
                continue
            if entry.name.startswith(".") and not partial.startswith("."):
                continue
            try:
                if entry.is_dir():
                    completions.append(os.path.join(entry.path, ""))
            except OSError:
                continue
            if len(completions) >= 8:
                break
        return {"completions": completions}

    def _attach_checkpoints(self):
        """Give the current engine's snapshots a private on-disk home."""
        if self.state_dir is None:
            return
        from .checkpoint_store import CheckpointStore
        key = hashlib.sha256(os.fsencode(os.path.normcase(str(self.engine.root)))).hexdigest()
        try:
            store = CheckpointStore(self.state_dir / "checkpoints" / key)
            self.engine.attach_checkpoint_store(store)
        except OSError:
            pass  # Memory-only snapshots; the failure surfaces on first use.

    def _handoff_summary(self, next_goal, *, session_id=None):
        if session_id is not None:
            if not self.workspace_store:
                raise RequestError(404, "当前工作台未启用会话保存。")
            history = self.workspace_store.history(session_id)
            return handoff.build({"messages": history["messages"]}, (), next_goal)
        if not self.bridge:
            raise RequestError(409, "请先完成一场项目对话，或在左侧选择一条历史会话续接。")
        return handoff.build(self.bridge.chat, self.engine.changed_files(), next_goal)

    def _prepare_handoff(self, next_goal, *, session_id=None):
        with self.lifecycle_lock:
            with self.work_lock:
                self._idle_workspace()
                package = self._handoff_summary(next_goal, session_id=session_id)
                old = self.bridge
                parent_id = session_id if session_id is not None else (getattr(old.chat, "journal", None).id if old and getattr(old.chat, "journal", None) else None)
            if old and not old.stopped:
                self._stop_bridge(old.id)
            with self.work_lock:
                self._archive_chat(old)
                self.handoff_pending = {**package, "parent_id": parent_id}
                return {"ok": True, **package}

    def _send_user_message(self, bridge, body):
        text, key = body["text"], body["id"]
        _text(text, 32 * 1024)
        attachments.validate_mentions(text)
        refs = body.get("refs", [])
        try:
            attachments.validate_refs(refs)
        except ValueError as exc:
            raise RequestError(400, str(exc)) from exc
        # A retry reuses the already read data and once-only rollback note.
        cache_key = (bridge.id, key) if isinstance(key, str) else None
        signature = hashlib.sha256(json.dumps({"text": text, "refs": refs}, ensure_ascii=False).encode("utf-8")).digest()
        cached = self.send_cache.get(cache_key)
        if cached:
            if cached != signature:
                raise RequestError(409, "同一消息 ID 的内容或引用已改变。")
            # Chat already owns the current outbound bytes, if still unsent.
            # A delivered retry needs its original payload identity only.
            return bridge.chat.send(bridge, key, text, body.get("after_message"))
        else:
            data = attachments.prepare(self.engine, refs)
            wire = attachments.compose(text, refs_data=data, reverted_files=self.reverted_files)
        result = bridge.chat.send(bridge, key, text, body.get("after_message"), wire_text=wire)
        if not cached:
            self.send_cache[cache_key] = signature
            self.reverted_files.clear()
        return result

    def _note_undo(self, result):
        for path in result.get("reverted_files", []):
            if path not in self.reverted_files:
                self.reverted_files.append(path)

    def _current_operation_bridge(self, bridge):
        return bridge is self.bridge or bridge is self.manual_bridge

    def _prepare_manual_batch(self, request, *, always_review=False):
        if self.manual_bridge and self.manual_bridge.turn and self.manual_bridge.turn.reply is None:
            raise RequestError(409, "已有手动批量请求，请先完成或拒绝当前审批。")
        self._archive_chat(self.manual_bridge)
        bridge = self.manual_bridge = Bridge("manual")
        turn = bridge.turn = Turn("manual-" + secrets.token_urlsafe(18), b"", "batch", "批量工具请求")
        turn.always_review = always_review
        turn.entry = bridge.chat.begin_tool("batch")
        # Manual batches keep their own history session; they never replace
        # the workspace's current live session.
        if self.workspace_store and getattr(bridge.chat, "journal", None) is None:
            bridge.chat.bind_journal(self.workspace_store.begin_session("manual"))
        return self._prepare_batch(bridge, turn, request["items"])

    def _manual_batch_status(self):
        bridge = self.manual_bridge
        if bridge is None or bridge.turn is None:
            return None
        turn = bridge.turn
        if turn.reply is not None:
            return {"state": "done", "manual_batch": turn.id, "reply": turn.reply, **json.loads(turn.reply)}
        return {"state": "pending", "manual_batch": turn.id, "preview": turn.preview,
                "running": turn.preview is None}

    def _undo_checkpoints(self, identifiers):
        identifiers = list(identifiers)
        if not identifiers:
            return {"status": "undone", "reverted_files": []}
        reverted = []
        while identifiers:
            identifier = identifiers.pop(0)
            with self.work_lock:
                self._idle_workspace()
                public, state = self.engine.preview_undo(identifier)
                if public["conflict"]:
                    if len(self.pending) >= self.max_pending:
                        raise RequestError(429, "请先处理已有审批。")
                    key = secrets.token_urlsafe(24)
                    op = Operation(state, "undo", engine=self.engine, undo_remaining=tuple(identifiers))
                    self.pending[key] = Ticket(time.monotonic() + self.ttl, op)
                    return {**public, "status": "conflict", "preview_id": key, "reverted_files": reverted}
                op = Operation(state, "undo", engine=self.engine)
            receipt = self._perform(op, reply_to_transport=False)
            result = receipt["result"]
            reverted.extend(result.get("reverted_files", []))
        return {"status": "undone", "reverted_files": list(dict.fromkeys(reverted)),
                "changes": self.engine.changed_files()}
