"""Private, bounded local transcript journals. Loaded sessions are display-only."""

import hashlib
import json
import math
import os
import re
import secrets
import stat
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None


MAX_SESSION_BYTES = 2 * 1024 * 1024
MAX_SESSIONS = 20
MAX_RECENT = 10
MAX_TOOL_PREVIEW = 4 * 1024
_ID = re.compile(r"[A-Za-z0-9_-]{1,80}\Z")
_FLAGS = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
_WARNING = "部分本机会话记录无法读取或保存，已跳过异常记录。"
_ARCHIVE_RESERVE = 256


def _timestamp(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 253402300799


def _clip(text, size=MAX_TOOL_PREVIEW):
    return text.encode("utf-8", errors="replace")[:size].decode("utf-8", errors="ignore")


def _trusted(info, *, directory=False):
    valid_type = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    return (valid_type and not getattr(info, "st_file_attributes", 0) & 0x400
            and (os.name != "posix" or info.st_uid == os.getuid() and not info.st_mode & 0o077))


def _directory(path):
    """Do not resolve through a linked or shared app-owned directory."""
    if path.exists() or path.is_symlink():
        if not _trusted(path.lstat(), directory=True):
            raise ValueError("本机记录目录不是私有普通目录。")
    else:
        path.mkdir(mode=0o700)
        if not _trusted(path.lstat(), directory=True):
            raise ValueError("本机记录目录已变化。")


def _read(path, limit):
    before = path.lstat()
    if not _trusted(before):
        raise ValueError("本机记录不是私有普通文件。")
    with os.fdopen(os.open(path, os.O_RDONLY | _FLAGS), "rb") as stream:
        after = os.fstat(stream.fileno())
        if not _trusted(after) or not os.path.samestat(before, after):
            raise ValueError("本机记录已变化。")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("本机记录超过大小限制。")
    return data


def _json(path, limit=64 * 1024):
    return json.loads(_read(path, limit).decode("utf-8"))


def _atomic(path, data):
    if path.exists() or path.is_symlink():
        if not _trusted(path.lstat()):
            raise ValueError("不能覆盖异常的本机记录。")
    raw = (json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=".desk-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            if os.name == "posix":
                os.fchmod(stream.fileno(), 0o600)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _summary_result(text):
    """Keep valid JSON and terminal facts even when a tool emitted a long log."""
    try:
        value = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return _clip(text)
    result = value.get("result") if isinstance(value, dict) else None
    if not isinstance(result, dict):
        return _clip(text)
    if len(text.encode("utf-8")) <= MAX_TOOL_PREVIEW:
        return text
    metadata = {key: result[key] for key in (
        "tool", "path", "cwd", "exit_code", "timed_out", "cancelled", "error", "code", "executed",
        "bytes_written", "status", "src", "dst", "authorization", "duration_ms") if key in result}
    if isinstance(result.get("files"), list):
        metadata["files"] = [{key: item[key] for key in ("path", "error", "start", "end", "next_start", "version")
                              if key in item} for item in result["files"][:8] if isinstance(item, dict)]
    metadata["preview_truncated"] = True
    field = "output" if isinstance(result.get("output"), str) else "text" if isinstance(result.get("text"), str) else None
    base = json.dumps({"result": metadata}, ensure_ascii=False, separators=(",", ":"))
    if field:
        remaining = max(0, MAX_TOOL_PREVIEW - len(base.encode("utf-8")) - 40)
        metadata[field] = _clip(result[field], remaining // 2)
    encoded = json.dumps({"result": metadata}, ensure_ascii=False, separators=(",", ":"))
    # Path/error strings are untrusted and may themselves consume the budget.
    if len(encoded.encode("utf-8")) > MAX_TOOL_PREVIEW:
        # Full, bounded path metadata is kept separately from the <=4KiB
        # text/output preview, including all eight paths of read.files.
        metadata = {key: result[key] for key in ("tool", "path", "cwd", "exit_code", "timed_out", "cancelled", "executed", "src", "dst") if key in result}
        if isinstance(result.get("files"), list):
            metadata["files"] = [{"path": item["path"]} for item in result["files"][:8]
                                 if isinstance(item, dict) and isinstance(item.get("path"), str)]
        metadata["preview_truncated"] = True
        encoded = json.dumps({"result": metadata}, ensure_ascii=False, separators=(",", ":"))
    return encoded


def stored_row(row):
    """Only serializable message fields; never save a runnable approval token."""
    fields = {"id", "role", "text", "state", "tool", "title", "detail", "result", "delivery",
              "text_truncated", "detail_truncated", "result_truncated", "tool_name", "command_error", "tool_error"}
    clean = {key: value for key, value in row.items() if key in fields and isinstance(value, (str, bool, int, float))}
    # A hand-edited/damaged local JSONL file can contain lone JSON Unicode
    # surrogates. Repair display-only strings before they reach HTTP UTF-8.
    clean = {key: value.encode("utf-8", errors="replace").decode("utf-8") if isinstance(value, str) else value
             for key, value in clean.items()}
    if clean.get("role") == "tool":
        for field in ("detail", "command_error", "tool_error"):
            if isinstance(clean.get(field), str):
                clean[field] = _clip(clean[field])
        if isinstance(clean.get("result"), str):
            try:
                value = json.loads(clean["result"])
                if isinstance(value, dict) and isinstance(value.get("result"), dict):
                    for key in ("checkpoint_id", "preview_id", "undo_id"):
                        value["result"].pop(key, None)
                    clean["result"] = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            except (ValueError, TypeError, RecursionError):
                pass
            full_result = clean["result"]
            clean["result"] = _summary_result(full_result)
            clean["result_truncated"] = clean["result"] != full_result or row.get("result_truncated", False)
    return clean


class SessionJournal:
    def __init__(self, store, identifier, kind, parent_id=None):
        self.store, self.id = store, identifier
        self.workspace_dir = store.workspace_dir
        self.path = store.sessions_dir / (identifier + ".jsonl")
        self.archived = self.exhausted = False
        self._written = {}
        self._append({"event": "session", "id": identifier, "kind": kind, "parent_id": parent_id,
                      "pid": os.getpid(), "created_at": time.time(), "updated_at": time.time()})

    def _append(self, event, *, allow_exhausted=False):
        if self.exhausted and not allow_exhausted:
            return False
        raw = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            self.store._ensure(self.workspace_dir)
            try:
                before = self.path.lstat()
            except FileNotFoundError:
                before = None
            if before is not None and not _trusted(before):
                raise ValueError("本机会话文件不安全。")
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | _FLAGS, 0o600)
            with os.fdopen(fd, "ab") as stream:
                current = os.fstat(stream.fileno())
                if not _trusted(current) or before is not None and not os.path.samestat(before, current):
                    raise ValueError("本机会话文件已变化。")
                cap = MAX_SESSION_BYTES if allow_exhausted else MAX_SESSION_BYTES - _ARCHIVE_RESERVE
                if current.st_size + len(raw) > cap:
                    if not allow_exhausted:
                        marker = (json.dumps({"event": "limit", "updated_at": time.time()}) + "\n").encode("utf-8")
                        if current.st_size + len(marker) <= MAX_SESSION_BYTES:
                            stream.write(marker)
                            stream.flush()
                        self.exhausted = True
                    raise ValueError("本机会话文件已达到 2 MiB 上限。")
                stream.write(raw)
                stream.flush()
                return True
        except (OSError, ValueError):
            self.store._warn("journal_write")
            return False

    def record(self, row):
        if self.archived:
            return
        clean = stored_row(row)
        row_id = clean.get("id")
        previous = self._written.get(row_id) if isinstance(row_id, str) else None
        if previous is not None:
            changed = {key: value for key, value in clean.items() if previous.get(key) != value}
            removed = [key for key in previous if key not in clean]
            if not changed and not removed:
                return
            event = {"event": "patch", "id": row_id, "set": changed, "updated_at": time.time()}
            if removed:
                event["unset"] = removed
            if self._append(event):
                self._written[row_id] = clean
            return
        if self._append({"event": "message", "row": clean, "updated_at": time.time()}) and isinstance(row_id, str):
            self._written[row_id] = clean

    def archive(self):
        if not self.archived:
            self._append({"event": "archived", "updated_at": time.time()}, allow_exhausted=True)
            self.archived = True
            self.store._active_ids.discard(self.id)
            self.store._prune()


class WorkspaceStore:
    def __init__(self, root, data_dir=None):
        self.data_dir = Path(data_dir) if data_dir is not None else Path.home() / ".gemini-local-desk"
        self.warning = self.warning_code = None
        self._active_ids = set()
        self._meta_cache = {}
        self._lock = threading.RLock()
        self.open_workspace(root)

    def _warn(self, code):
        # One display string, but every storage failure keeps a stable code.
        self.warning, self.warning_code = _WARNING, code

    def _ensure(self, workspace_dir=None):
        # The selected base's parent is outside our ownership. All app-owned
        # descendants are private and checked again before every operation.
        _directory(self.data_dir)
        _directory(self.data_dir / "workspaces")
        directory = self.workspace_dir if workspace_dir is None else workspace_dir
        _directory(directory)
        _directory(directory / "sessions")

    @contextmanager
    def _store_lock(self):
        """Serialize in-process and cross-process mutations to recent.json, meta.json, and pruning."""
        with self._lock:
            _directory(self.data_dir)
            lock_path = self.data_dir / ".store.lock"
            if lock_path.exists() or lock_path.is_symlink():
                if not _trusted(lock_path.lstat()):
                    raise ValueError("本机记录锁文件不安全。")
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | _FLAGS, 0o600)
            with os.fdopen(fd, "r+b") as lock:
                current = os.fstat(lock.fileno())
                if not _trusted(current) or not os.path.samestat(current, lock_path.lstat()):
                    raise ValueError("本机记录锁文件已变化。")
                if fcntl is not None:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                elif msvcrt is not None:
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    if fcntl is not None:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
                    elif msvcrt is not None:
                        lock.seek(0)
                        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)

    def open_workspace(self, root, mode=None):
        root = Path(root).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("工作区必须是有效目录。")
        self.root = root
        self._meta_cache.clear()
        identifier = hashlib.sha256(os.fsencode(str(root))).hexdigest()[:24]
        self.workspace_dir = self.data_dir / "workspaces" / identifier
        self.sessions_dir = self.workspace_dir / "sessions"
        self.mode = mode if isinstance(mode, str) and mode in {"ask", "read", "write", "all"} else "read"
        try:
            with self._store_lock():
                self._ensure()
                if mode is None:
                    try:
                        previous = _json(self.workspace_dir / "meta.json")
                        if (isinstance(previous, dict) and previous.get("path") == str(root)
                                and isinstance(previous.get("mode"), str)
                                and previous["mode"] in {"ask", "read", "write", "all"}):
                            self.mode = previous["mode"]
                    except FileNotFoundError:
                        pass
                    except (OSError, ValueError, RecursionError):
                        self._warn("workspace_open")
                _atomic(self.workspace_dir / "meta.json", {"path": str(root), "name": root.name,
                                                          "updated_at": time.time(), "mode": self.mode})
                recent = self._recent()
                recent = [{"path": str(root), "name": root.name, "updated_at": time.time()},
                          *(item for item in recent if item["path"] != str(root))][:MAX_RECENT]
                _atomic(self.data_dir / "recent.json", recent)
        except (OSError, ValueError, RecursionError):
            self._warn("workspace_open")

    def _recent(self):
        try:
            data = _json(self.data_dir / "recent.json")
        except FileNotFoundError:
            return []
        except (OSError, ValueError, RecursionError):
            self._warn("recent_read")
            return []
        if not isinstance(data, list):
            self._warn("recent_read")
            return []
        valid = []
        for item in data[:MAX_RECENT]:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str):
                self._warn("recent_read")
                continue
            path = Path(item["path"])
            if path.is_absolute() and path.is_dir():
                stamp = item.get("updated_at", 0)
                valid.append({"path": str(path), "name": path.name, "updated_at": stamp if _timestamp(stamp) else 0})
        return valid

    def begin_session(self, kind, parent_id=None):
        if kind not in {"mac", "web", "manual"}:
            raise ValueError("未知的会话来源。")
        if parent_id is not None and (not isinstance(parent_id, str) or not _ID.fullmatch(parent_id)):
            raise ValueError("原会话标识无效。")
        try:
            with self._store_lock():
                self._prune_unlocked(reserve=1)
                if len(self._list()) >= MAX_SESSIONS:
                    raise ValueError("本项目已有 20 份活动会话，请先结束或归档旧会话。")
                identifier = f"s{time.time_ns()}_{secrets.token_hex(4)}"
                self._active_ids.add(identifier)
                return SessionJournal(self, identifier, kind, parent_id)
        except OSError:
            self._warn("session_begin")
            identifier = f"s{time.time_ns()}_{secrets.token_hex(4)}"
            self._active_ids.add(identifier)
            return SessionJournal(self, identifier, kind, parent_id)

    def _load(self, identifier):
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
            raise ValueError("会话标识无效。")
        self._ensure()
        data = _read(self.sessions_dir / (identifier + ".jsonl"), MAX_SESSION_BYTES)
        rows, meta = {}, {"id": identifier, "title": "项目对话", "updated_at": 0, "parent_id": None,
                          "archived": False, "explicit_archived": False, "pid": None, "truncated": False}
        for line in data.splitlines():
            try:
                event = json.loads(line.decode("utf-8"))
                if not isinstance(event, dict):
                    raise ValueError("无效的会话记录。")
                stamp = event.get("updated_at", 0)
                if _timestamp(stamp):
                    meta["updated_at"] = max(meta["updated_at"], stamp)
                if event.get("event") == "session":
                    meta["parent_id"] = event.get("parent_id") if _ID.fullmatch(str(event.get("parent_id", ""))) else None
                    meta["kind"] = event.get("kind") if event.get("kind") in {"mac", "web", "manual"} else "web"
                    pid = event.get("pid")
                    if type(pid) is int and pid > 0:
                        meta["pid"] = pid
                elif event.get("event") == "renamed":
                    title = event.get("title")
                    if isinstance(title, str) and title.strip():
                        meta["custom_title"] = (title.replace("\r", " ").replace("\n", " ")[:120]
                                                .encode("utf-8", errors="replace").decode("utf-8"))
                elif event.get("event") == "archived":
                    meta["archived"] = True
                    meta["explicit_archived"] = True
                elif event.get("event") == "limit":
                    meta["truncated"] = True
                elif event.get("event") == "message":
                    row = event.get("row")
                    if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                            or row.get("role") not in {"user", "assistant", "tool", "system"}
                            or not isinstance(row.get("text"), str)):
                        raise ValueError("无效的会话消息。")
                    rows[row["id"]] = stored_row(row)
                elif event.get("event") == "patch":
                    row_id = event.get("id")
                    updates = event.get("set")
                    removals = event.get("unset", [])
                    if (not isinstance(row_id, str) or row_id not in rows
                            or not isinstance(updates, dict)
                            or not isinstance(removals, list) or any(not isinstance(k, str) for k in removals)):
                        raise ValueError("无效的会话状态补丁。")
                    merged = dict(rows[row_id])
                    for key in removals:
                        if key not in {"id", "role", "text"}:
                            merged.pop(key, None)
                    merged.update(updates)
                    if (merged.get("id") != row_id
                            or merged.get("role") not in {"user", "assistant", "tool", "system"}
                            or not isinstance(merged.get("text"), str)):
                        raise ValueError("无效的会话状态补丁。")
                    rows[row_id] = stored_row(merged)
                else:
                    raise ValueError("未知的会话记录。")
            except (ValueError, UnicodeError, TypeError, RecursionError):
                self._warn("session_read")
                continue
        messages = list(rows.values())
        first = next((row["text"] for row in messages if row["role"] == "user"), "项目对话")
        meta["title"] = meta.pop("custom_title", None) or _clip(first.replace("\n", " "), 120)
        # Journals abandoned by a previous process are historical too. Loading
        # them is never a request to revive a bridge or an approval ticket.
        meta["archived"] = meta["archived"] or identifier not in self._active_ids
        for row in messages:
            if row.get("state") in {"queued", "pending", "running"}:
                row["state"] = "interrupted"
            row.pop("preview_id", None)
        return meta, messages

    def _list(self):
        sessions = []
        try:
            self._ensure()
            for path in self.sessions_dir.glob("*.jsonl"):
                try:
                    info = path.lstat()
                    if not _trusted(info):
                        raise ValueError("本机会话文件不安全。")
                    signature = (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
                                 getattr(info, "st_uid", None), info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                    cached = self._meta_cache.get(str(path))
                    if cached and cached[0] == signature:
                        meta = dict(cached[1])
                        meta["archived"] = meta["archived"] or path.stem not in self._active_ids
                    else:
                        meta, _ = self._load(path.stem)
                        self._meta_cache[str(path)] = signature, dict(meta)
                    sessions.append(meta)
                except (ValueError, OSError):
                    self._warn("session_list")
        except (ValueError, OSError):
            self._warn("session_list")
        return sorted(sessions, key=lambda item: item["updated_at"], reverse=True)

    @staticmethod
    def _other_process_alive(pid):
        if os.name != "posix" or type(pid) is not int or pid <= 0 or pid == os.getpid():
            return False
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False

    def _prune_unlocked(self, reserve=0):
        sessions = self._list()
        excess = len(sessions) + reserve - MAX_SESSIONS
        for item in reversed(sessions):
            if excess <= 0:
                break
            if not item["archived"]:
                continue
            if not item.get("explicit_archived") and self._other_process_alive(item.get("pid")):
                continue
            try:
                path = self.sessions_dir / (item["id"] + ".jsonl")
                if _trusted(path.lstat()):
                    path.unlink()
                    self._meta_cache.pop(str(path), None)
                    excess -= 1
            except OSError:
                self._warn("session_prune")

    def _prune(self, reserve=0):
        try:
            with self._store_lock():
                self._prune_unlocked(reserve=reserve)
        except (OSError, ValueError):
            self._warn("session_prune")

    def overview(self):
        workspaces = [{**item, "current": item["path"] == str(self.root)} for item in self._recent()]
        sessions = self._list()
        return {"workspaces": workspaces, "sessions": sessions,
                "warning": self.warning, "warning_code": self.warning_code}

    def forget(self, path):
        """Remove one non-current workspace's local records and recent entry."""
        if not isinstance(path, str) or not path or len(path) > 4096 or "\x00" in path:
            raise ValueError("请选择有效的项目路径。")
        if os.path.normcase(path) == os.path.normcase(str(self.root)):
            raise ValueError("不能移除当前项目的本地记录。")
        try:
            with self._store_lock():
                self._ensure()
                identifier = hashlib.sha256(os.fsencode(path)).hexdigest()[:24]
                directory = self.workspace_dir.parent / identifier
                removed = 0
                try:
                    directory_info = directory.lstat()
                except FileNotFoundError:
                    directory_info = None
                except OSError:
                    raise ValueError("无法核对该项目的本地记录，已停止移除。") from None
                if directory_info is not None:
                    try:
                        if directory == self.workspace_dir or not _trusted(directory_info, directory=True):
                            raise ValueError("本地记录目录不安全，已停止移除。")
                        meta = _json(directory / "meta.json")
                    except (OSError, ValueError, RecursionError):
                        raise ValueError("无法核对该项目的本地记录，已停止移除。") from None
                    # The directory name already pins the exact path string; the stored
                    # meta must agree before anything is deleted.
                    if not isinstance(meta, dict) or meta.get("path") != path:
                        raise ValueError("本地记录与该项目不匹配，已停止移除。")
                    try:
                        sessions = directory / "sessions"
                        # Validate the complete deletion set before removing anything.
                        # Never follow linked directories or remove unknown contents.
                        planned = []
                        directories = [(directory, directory_info)]
                        for entry in directory.iterdir():
                            info = entry.lstat()
                            if entry.name == "sessions" and _trusted(info, directory=True):
                                directories.append((entry, info))
                                for record in entry.iterdir():
                                    record_info = record.lstat()
                                    if record.suffix != ".jsonl" or not _ID.fullmatch(record.stem) or not _trusted(record_info):
                                        raise ValueError("会话目录含有异常记录，已停止移除。")
                                    planned.append((record, record_info))
                            elif entry.name == "meta.json" and _trusted(info):
                                planned.append((entry, info))
                            else:
                                raise ValueError("本地记录目录含有未知或不安全的内容，已停止移除。")
                        for entry, before in directories + planned:
                            current = entry.lstat()
                            if (not _trusted(current, directory=stat.S_ISDIR(before.st_mode))
                                    or not os.path.samestat(before, current)):
                                raise ValueError("本地记录已变化，已停止移除。")
                        for entry, _ in planned:
                            entry.unlink()
                            removed += entry.parent == sessions
                        if len(directories) > 1:
                            sessions.rmdir()
                        directory.rmdir()
                    except OSError:
                        self._warn("workspace_forget")
                        raise ValueError("无法删除该项目的本地记录。") from None
                try:
                    recent = [item for item in self._recent() if item["path"] != path]
                    _atomic(self.data_dir / "recent.json", recent)
                except (OSError, ValueError):
                    self._warn("workspace_forget")
                    raise ValueError("无法更新最近项目列表。") from None
                self._meta_cache = {k: v for k, v in self._meta_cache.items() if not k.startswith(str(directory))}
                return {"path": path, "removed_sessions": removed}
        except OSError:
            self._warn("workspace_forget")
            raise ValueError("无法访问本机记录目录。") from None

    def history(self, identifier, before=None):
        try:
            meta, messages = self._load(identifier)
        except (ValueError, OSError) as exc:
            self._warn("session_read")
            raise ValueError("无法读取这份本机会话，请选择其他记录。") from exc
        payload = {"messages": messages, "session": meta, "read_only": True, "can_send": False,
                   "state": "archived", "bridge": None, "revision": 0, "draft": "", "truncated": meta["truncated"],
                   "total": len(messages), "warning": self.warning}
        if before is None:
            return payload
        if type(before) is not int or before < 0:
            raise ValueError("分页参数无效。")
        # Zero opens the newest window. Later cursors are exclusive message
        # indices, so appending newer rows cannot shift an older page.
        end = len(messages) if before == 0 else min(before, len(messages))
        start = max(0, end - 80)
        payload["messages"] = messages[start:end]
        payload["next_before"] = start if start > 0 else None
        return payload

    def _session_path(self, identifier):
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
            raise ValueError("会话标识无效。")
        return self.sessions_dir / (identifier + ".jsonl")

    def rename(self, identifier, title):
        title = title.strip() if isinstance(title, str) else ""
        if not title or len(title) > 120:
            raise ValueError("会话标题应为 1 至 120 个字符。")
        title = title.replace("\r", " ").replace("\n", " ").encode("utf-8", errors="replace").decode("utf-8")
        self._ensure()
        path = self._session_path(identifier)
        event = {"event": "renamed", "title": title, "updated_at": time.time()}
        raw = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            before = path.lstat()
            if not _trusted(before):
                raise ValueError("本机会话文件不安全。")
        except FileNotFoundError:
            raise ValueError("找不到这份会话记录。") from None
        except OSError:
            self._warn("session_rename")
            raise ValueError("无法核对本机会话。") from None
        try:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | _FLAGS)
            with os.fdopen(fd, "ab") as stream:
                current = os.fstat(stream.fileno())
                if not _trusted(current) or not os.path.samestat(before, current):
                    raise ValueError("本机会话文件已变化。")
                if current.st_size + len(raw) > MAX_SESSION_BYTES - _ARCHIVE_RESERVE:
                    raise ValueError("会话记录已接近 2 MiB 上限，无法重命名；原记录已保留。")
                stream.write(raw)
        except OSError:
            self._warn("session_rename")
            raise ValueError("无法更新会话标题。") from None
        self._meta_cache.pop(str(path), None)
        return {"id": identifier}

    def delete(self, identifier):
        self._ensure()
        path = self._session_path(identifier)
        try:
            info = path.lstat()
        except FileNotFoundError:
            raise ValueError("找不到这份会话记录。") from None
        if not _trusted(info):
            raise ValueError("本机会话文件不安全。")
        try:
            path.unlink()
        except OSError:
            self._warn("session_delete")
            raise ValueError("无法删除这份会话。") from None
        self._meta_cache.pop(str(path), None)
        self._active_ids.discard(identifier)
        return {"id": identifier}
