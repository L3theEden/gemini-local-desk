"""Store explicitly approved, workspace-scoped literal commands."""

import json
import os
import re
import stat
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path, PurePosixPath


MAX_ALLOWLIST_ENTRIES = 64
MAX_ALLOWLIST_BYTES = 64 * 1024
_MAX_COMMAND_LENGTH = 4 * 1024
_PROGRAM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_ARGUMENT = re.compile(r"[A-Za-z0-9_./:=+@,-]+")
_FIELDS = {"command", "cwd", "program", "program_identity", "directory_identity"}
_FLAGS = (getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
          | getattr(os, "O_BINARY", 0))
_DAMAGED = "无法读取当前项目的命令白名单。请检查本机配置。"

# Object and index inspection does not need a pager, optional index writes,
# filesystem monitor, or network access for missing objects in partial clones.
_REPO_GIT = ("git --no-pager --no-lazy-fetch --no-optional-locks -c core.fsmonitor=false "
             "--git-dir=.git --work-tree=.")
_STAGED_DIFF = "diff --cached --no-ext-diff --no-textconv --ignore-submodules=all --no-renames"
COMMAND_PRESETS = {
    "git-inspect": ("Git 常用检查", "查看分支、提交、暂存差异与文件清单。适用于 Git 工作区根目录。", (
        "git --version",
        f"{_REPO_GIT} branch --show-current",
        f"{_REPO_GIT} rev-parse HEAD",
        f"{_REPO_GIT} rev-parse --short HEAD",
        f"{_REPO_GIT} log --oneline -n 10 --no-show-signature --no-notes",
        f"{_REPO_GIT} show --format=short --no-patch --no-show-signature --no-notes HEAD",
        f"{_REPO_GIT} {_STAGED_DIFF} --stat --stat-count=30",
        f"{_REPO_GIT} ls-files --cached",
        f"{_REPO_GIT} ls-files --others --exclude-standard",
    )),
    "git-status": ("Git 工作区状态", "列出已跟踪文件的改动和未跟踪文件。Git 可能调用已配置的 clean 或 process 过滤器，请仅为信任的项目添加。", (
        f"{_REPO_GIT} status --porcelain=v1 --ignore-submodules=all --no-renames",
    )),
    "system-inspect": ("系统检查", "查看时间、工作目录、系统名称和 CPU 架构，以及验证命令往返。仅显示本机可直接运行的程序。", (
        "date", "date -u", "echo", "pwd", "uname -s", "uname -m",
    )),
}


def _key(entry):
    return entry["command"], entry["cwd"]


def literal_argv(text):
    """Parse the limited grammar for direct execution, preserving argument boundaries."""
    if not isinstance(text, str) or not text or len(text) > _MAX_COMMAND_LENGTH:
        raise ValueError("白名单命令长度应在 4 KiB 以内。")
    argv = tuple(part for part in text.split(" ") if part)
    if (not argv or not _PROGRAM.fullmatch(argv[0])
            or any(not _ARGUMENT.fullmatch(part) for part in argv[1:])):
        raise ValueError("白名单仅支持独立程序名称和不含引号、转义或 Shell 控制符的字面参数。")
    return argv


def _identity(value, length):
    return (isinstance(value, (tuple, list)) and len(value) == length
            and all(type(item) is int and item.bit_length() <= 128 for item in value))


def _rule(value):
    if not isinstance(value, dict) or set(value) != _FIELDS:
        raise ValueError("命令白名单条目格式不正确。")
    literal_argv(value["command"])
    cwd, program = value["cwd"], value["program"]
    if (not isinstance(cwd, str) or not cwd or len(cwd) > 1024 or "\\" in cwd or "\x00" in cwd
            or PurePosixPath(cwd).is_absolute() or ".." in PurePosixPath(cwd).parts
            or not isinstance(program, str) or "\x00" in program or not Path(program).is_absolute()
            or not _identity(value["program_identity"], 4)
            or not _identity(value["directory_identity"], 2)):
        raise ValueError("命令白名单的工作目录或程序记录无效。")
    return {**value, "program_identity": list(value["program_identity"]),
            "directory_identity": list(value["directory_identity"])}


def _unique_pairs(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("命令白名单含有重复字段。")
    return value


def _untrusted(info):
    return (bool(getattr(info, "st_file_attributes", 0) & 0x400)
            or os.name == "posix" and (info.st_uid != os.getuid() or bool(info.st_mode & 0o022)))


def _check_file(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or _untrusted(info):
        raise ValueError("命令白名单配置必须是用户拥有的普通文件。")


class Allowlist:
    def __init__(self, path):
        self.path = Path(path) if path is not None else None
        self.warning = None
        self._entries = []
        self._lock = threading.Lock()

    def _check_directories(self, *, create=False):
        parent = self.path.parent
        directories = (parent,)
        if parent.name == "allowlists" and parent.parent.name == ".gemini-local-desk":
            directories = (parent.parent, parent)
        for directory in directories:
            if create:
                directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or _untrusted(info):
                raise ValueError("命令白名单配置目录必须是用户拥有的普通目录。")

    def _read(self):
        if self.path is None:
            return [_rule(entry) for entry in self._entries]
        try:
            self._check_directories()
            before = self.path.lstat()
            _check_file(before)
            with os.fdopen(os.open(self.path, os.O_RDONLY | _FLAGS), "rb") as stream:
                after = os.fstat(stream.fileno())
                _check_file(after)
                if not os.path.samestat(before, after):
                    raise ValueError("命令白名单文件正在更新。")
                raw = stream.read(MAX_ALLOWLIST_BYTES + 1)
        except FileNotFoundError:
            return []
        if len(raw) > MAX_ALLOWLIST_BYTES:
            raise ValueError("命令白名单文件超过 64 KiB。")
        entries = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if not isinstance(entries, list) or len(entries) > MAX_ALLOWLIST_ENTRIES:
            raise ValueError("命令白名单必须是最多 64 条规则的数组。")
        cleaned = [_rule(entry) for entry in entries]
        if len({_key(entry) for entry in cleaned}) != len(cleaned):
            raise ValueError("命令白名单含有重复条目。")
        return cleaned

    def entries(self):
        try:
            entries = self._read()
        except (OSError, ValueError, RecursionError):
            self.warning = _DAMAGED
            return []
        self.warning = None
        return entries

    def match(self, command, cwd):
        return next((entry for entry in self.entries()
                     if _key(entry) == (command, cwd)), None)

    @contextmanager
    def _writer(self):
        with self._lock:
            if self.path is None:
                yield
                return
            self._check_directories(create=True)
            lock_path = self.path.with_name(self.path.name + ".lock")
            try:
                _check_file(lock_path.lstat())
            except FileNotFoundError:
                pass
            with os.fdopen(os.open(lock_path, os.O_RDWR | os.O_CREAT | _FLAGS, 0o600), "r+b") as lock:
                info = os.fstat(lock.fileno())
                _check_file(info)
                if not os.path.samestat(info, lock_path.lstat()):
                    raise ValueError("命令白名单锁文件已变化。")
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock, fcntl.LOCK_EX)
                yield
                # Closing the file descriptor releases the lock across processes.

    def _write(self, entries):
        payload = (json.dumps(entries, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(payload) > MAX_ALLOWLIST_BYTES:
            raise ValueError("命令白名单文件超过 64 KiB。")
        if self.path is None:
            self._entries = [_rule(entry) for entry in entries]
            return
        fd, temporary = tempfile.mkstemp(prefix=".allowlist-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def _update(self, change, expected=None):
        with self._writer():
            try:
                entries = self._read()
            except (OSError, ValueError, RecursionError) as exc:
                self.warning = _DAMAGED
                raise ValueError(_DAMAGED) from exc
            self.warning = None
            if expected is not None and entries != expected:
                raise ValueError("命令白名单已变化，请核对后重试。")
            updated = change(entries)
            if len(updated) > MAX_ALLOWLIST_ENTRIES:
                raise ValueError("命令白名单最多 64 条。")
            if updated != entries:
                self._write(updated)
            return entries, updated

    def add(self, rule, *, expected=None):
        rule = _rule(rule)
        return self._update(lambda entries: [entry for entry in entries if _key(entry) != _key(rule)] + [rule],
                            expected)[1]

    def add_missing(self, rules):
        candidates = {_key(rule): rule for rule in map(_rule, rules)}

        def append_new(entries):
            existing = {_key(entry) for entry in entries}
            return entries + [rule for key, rule in candidates.items() if key not in existing]

        before, after = self._update(append_new)
        return after, len(after) - len(before)

    def remove(self, command, cwd):
        return self._update(lambda entries: [entry for entry in entries if _key(entry) != (command, cwd)])[1]
