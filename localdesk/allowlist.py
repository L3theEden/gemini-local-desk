"""Store explicitly approved, workspace-scoped literal trusted commands (Schema v2)."""

import json
import os
import re
import stat
import tempfile
import threading
import unicodedata
from contextlib import contextmanager
from pathlib import Path, PurePosixPath


MAX_ALLOWLIST_ENTRIES = 64
MAX_ALLOWLIST_BYTES = 64 * 1024
MAX_ALIAS_LENGTH = 40
_MAX_COMMAND_LENGTH = 4 * 1024
_PROGRAM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_ARGUMENT = re.compile(r"[A-Za-z0-9_./:=+@,-]+")
_REQUIRED_FIELDS = frozenset({"command", "cwd", "program", "program_identity", "directory_identity"})
_OPTIONAL_FIELDS = frozenset({"alias", "source"})
_ALL_FIELDS = _REQUIRED_FIELDS | _OPTIONAL_FIELDS
_SOURCES = frozenset({"user", "discovered", "legacy_task"})
_FLAGS = (getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
          | getattr(os, "O_BINARY", 0))
_DAMAGED = "无法读取当前项目的受信任命令配置。请检查本机配置。"


def _key(entry):
    return entry["command"], entry["cwd"]


def _binding_tuple(entry):
    return (
        entry["command"],
        entry["cwd"],
        entry["program"],
        list(entry["program_identity"]),
        list(entry["directory_identity"]),
    )


def same_binding(first, second):
    """Compare security-relevant command, directory and executable identities."""
    if not isinstance(first, dict) or not isinstance(second, dict):
        return False
    if not (_REQUIRED_FIELDS.issubset(first) and _REQUIRED_FIELDS.issubset(second)):
        return False
    return _binding_tuple(first) == _binding_tuple(second)


def literal_argv(text):
    """Parse the limited grammar for direct execution, preserving argument boundaries."""
    if not isinstance(text, str) or not text or len(text) > _MAX_COMMAND_LENGTH:
        raise ValueError("受信任命令长度应在 4 KiB 以内。")
    argv = tuple(part for part in text.split(" ") if part)
    if (not argv or not _PROGRAM.fullmatch(argv[0])
            or any(not _ARGUMENT.fullmatch(part) for part in argv[1:])):
        raise ValueError("受信任命令仅支持独立程序名称和不含引号、转义或 Shell 控制符的字面参数。")
    return argv


def validate_alias(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("受信任命令别名必须是字符串。")
    cleaned = value.strip()
    if len(cleaned) > MAX_ALIAS_LENGTH:
        raise ValueError(f"受信任命令别名长度应在 {MAX_ALIAS_LENGTH} 个字符以内。")
    if any(unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for ch in cleaned):
        raise ValueError("受信任命令别名不能包含控制字符或换行。")
    return cleaned


def _identity(value, length):
    return (isinstance(value, (tuple, list)) and len(value) == length
            and all(type(item) is int and item.bit_length() <= 128 for item in value))


def _rule(value):
    if not isinstance(value, dict):
        raise ValueError("受信任命令条目格式不正确。")
    keys = set(value)
    if not _REQUIRED_FIELDS.issubset(keys) or not keys.issubset(_ALL_FIELDS):
        raise ValueError("受信任命令条目格式不正确。")
    literal_argv(value["command"])
    cwd, program = value["cwd"], value["program"]
    if (not isinstance(cwd, str) or not cwd or len(cwd) > 1024 or "\\" in cwd or "\x00" in cwd
            or PurePosixPath(cwd).is_absolute() or ".." in PurePosixPath(cwd).parts
            or not isinstance(program, str) or "\x00" in program or not Path(program).is_absolute()
            or not _identity(value["program_identity"], 4)
            or not _identity(value["directory_identity"], 2)):
        raise ValueError("受信任命令的工作目录或程序记录无效。")
    alias = validate_alias(value.get("alias", ""))
    source = value.get("source", "user")
    if not isinstance(source, str) or source not in _SOURCES:
        raise ValueError("受信任命令来源标记无效。")
    return {
        "command": value["command"],
        "cwd": cwd,
        "program": program,
        "program_identity": list(value["program_identity"]),
        "directory_identity": list(value["directory_identity"]),
        "alias": alias,
        "source": source,
    }


def _unique_pairs(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("受信任命令配置含有重复字段。")
    return value


def _untrusted(info):
    return (bool(getattr(info, "st_file_attributes", 0) & 0x400)
            or os.name == "posix" and (info.st_uid != os.getuid() or bool(info.st_mode & 0o022)))


def _check_file(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or _untrusted(info):
        raise ValueError("受信任命令配置必须是用户拥有的普通文件。")


class Allowlist:
    def __init__(self, path):
        self.path = Path(path) if path is not None else None
        self.warning = None
        self._entries = []
        self._lock = threading.Lock()
        self._read_cache = None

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
                raise ValueError("受信任命令配置目录必须是用户拥有的普通目录。")

    def _read(self):
        if self.path is None:
            return [_rule(entry) for entry in self._entries]
        try:
            self._check_directories()
            before = self.path.lstat()
            _check_file(before)
            signature = (before.st_dev, before.st_ino, before.st_mode, before.st_nlink,
                         getattr(before, "st_uid", None), before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            cached = self._read_cache
            if cached is not None and cached[0] == signature:
                return [dict(item) for item in cached[1]]
            with os.fdopen(os.open(self.path, os.O_RDONLY | _FLAGS), "rb") as stream:
                after = os.fstat(stream.fileno())
                _check_file(after)
                if not os.path.samestat(before, after):
                    raise ValueError("受信任命令文件正在更新。")
                raw = stream.read(MAX_ALLOWLIST_BYTES + 1)
        except FileNotFoundError:
            self._read_cache = None
            return []
        if len(raw) > MAX_ALLOWLIST_BYTES:
            raise ValueError("受信任命令文件超过 64 KiB。")
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique_pairs)
        if isinstance(data, dict) and data.get("schema_version") == 2 and set(data) == {"schema_version", "entries"}:
            entries = data["entries"]
        else:
            entries = data
        if not isinstance(entries, list) or len(entries) > MAX_ALLOWLIST_ENTRIES:
            raise ValueError("受信任命令必须是最多 64 条规则的数组。")
        cleaned = [_rule(entry) for entry in entries]
        if len({_key(entry) for entry in cleaned}) != len(cleaned):
            raise ValueError("受信任命令含有重复条目。")
        self._read_cache = (signature, tuple(dict(item) for item in cleaned))
        return cleaned

    def entries(self):
        try:
            entries = self._read()
        except (OSError, ValueError, RecursionError):
            self._read_cache = None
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
                    raise ValueError("受信任命令锁文件已变化。")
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
            raise ValueError("受信任命令文件超过 64 KiB。")
        if self.path is None:
            self._entries = [_rule(entry) for entry in entries]
            return
        fd, temporary = tempfile.mkstemp(prefix=".allowlist-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                if os.name == "posix":
                    os.fchmod(stream.fileno(), 0o600)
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
                raise ValueError("白名单已变化，请核对后重试。")
            updated = change(entries)
            if len(updated) > MAX_ALLOWLIST_ENTRIES:
                raise ValueError("受信任命令最多 64 条。")
            if updated != entries:
                self._write(updated)
            return entries, updated

    def add(self, rule, *, expected=None):
        rule = _rule(rule)

        def upsert(entries):
            preserved = []
            inherited_alias = rule["alias"]
            inherited_source = rule["source"]
            for entry in entries:
                if _key(entry) == _key(rule):
                    if not inherited_alias and entry.get("alias"):
                        inherited_alias = entry["alias"]
                    if inherited_source == "user" and entry.get("source") == "discovered" and not rule["alias"]:
                        inherited_source = entry["source"]
                    continue
                preserved.append(entry)
            return preserved + [{**rule, "alias": inherited_alias, "source": inherited_source}]

        return self._update(upsert, expected)[1]


    def remove(self, command, cwd):
        return self._update(lambda entries: [entry for entry in entries if _key(entry) != (command, cwd)])[1]
