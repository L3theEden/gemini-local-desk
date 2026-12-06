"""Small workspace tools. The HTTP/desktop layer owns user approval and its lifetime."""

from __future__ import annotations

import codecs
import difflib
import fnmatch
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import signal
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from . import context as project_context
from . import discovery
from . import search
from .checkpoints import Checkpoints, FileState, diff_hunks, line_stats
from .allowlist import literal_argv
from .git_command import git_commands
from .tool_contract import EDIT_ITEM, READ_BYTES, READ_LINES, TOOL_ARGS

MAX_FILE = 512 * 1024
MAX_READ = 32 * 1024
MAX_RANGE_FILE = 8 * 1024 * 1024
MAX_OUTPUT = 32 * 1024
MAX_COMMAND = 4 * 1024
TASK_TIMEOUT = 30
MAX_COMMAND_TIMEOUT = 600
MAX_ENTRIES = 200
MAX_SCAN = 4000
# Dotfiles and these common key/credential names are excluded at every depth,
# except an explicit allowlist of common non-secret engineering config entries.
PRIVATE_NAMES = (
    "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "id_rsa*",
    "id_ed25519*", "id_ecdsa*", "id_dsa*", "credentials*", "secrets", "secrets.*",
    "service-account*.json", "service_account*.json",
)
SAFE_DOT_NAMES = frozenset({
    ".github", ".gitignore", ".gitattributes", ".editorconfig", ".dockerignore",
    ".nvmrc", ".node-version", ".python-version", ".ruby-version", ".tool-versions",
    ".eslintrc", ".eslintrc.js", ".eslintrc.cjs", ".eslintrc.mjs", ".eslintrc.json",
    ".eslintrc.yml", ".eslintrc.yaml", ".eslintignore",
    ".prettierrc", ".prettierrc.js", ".prettierrc.cjs", ".prettierrc.mjs",
    ".prettierrc.json", ".prettierrc.yml", ".prettierrc.yaml", ".prettierignore",
    ".stylelintrc", ".stylelintrc.json", ".babelrc", ".browserslistrc",
    ".flake8", ".pylintrc", ".pre-commit-config.yaml", ".vscode",
})
SAFE_VSCODE_FILES = frozenset({"settings.json", "tasks.json", "extensions.json"})
DEVICE_NAME = re.compile(r"^(con|prn|aux|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])(?:\.|$)", re.I)
DOS_ALIAS = re.compile(r"~[1-9][0-9]*(?:\.[^.]{0,3})?$")
POSIX = os.name == "posix"


def _private(name):
    folded = name.casefold()
    if any(fnmatch.fnmatchcase(folded, p) for p in PRIVATE_NAMES):
        return True
    return name.startswith(".") and folded not in SAFE_DOT_NAMES


def _private_parts(parts):
    if any(_private(p) for p in parts):
        return True
    for index, part in enumerate(parts):
        if part.casefold() == ".vscode" and index + 1 < len(parts):
            if index + 2 < len(parts) or parts[index + 1].casefold() not in SAFE_VSCODE_FILES:
                return True
    return False


def _invalid_name(name):
    return (not name or name.endswith((" ", ".")) or DEVICE_NAME.match(name)
            or (not POSIX and DOS_ALIAS.search(name))
            or any(ord(c) < 32 or c in '\\<>:"|?*\x7f' for c in name)
            or any(0xD800 <= ord(c) <= 0xDFFF for c in name))


def _relative(value, allow_root=False):
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise ValueError("请提供工作目录内的相对路径。")
    path = PurePosixPath(value)
    if path.is_absolute() or (not allow_root and not path.parts) or len(path.parts) > 64:
        raise ValueError("请提供工作目录内的相对路径。")
    if _private_parts(path.parts) or any(_invalid_name(p) for p in path.parts):
        raise ValueError("路径包含受保护的名称或无效字符。")
    return path.as_posix()


def _link(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _regular(st):
    return stat.S_ISREG(st.st_mode) and not _link(st) and st.st_nlink == 1


def _stamp(st):
    return (st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _read_version(revision):
    return hashlib.sha256(repr(revision).encode("ascii")).hexdigest()


def _text(data):
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("文件不是 UTF-8 文本。") from exc
    if "\x00" in value:
        raise ValueError("文件含有二进制数据。")
    return value


@contextmanager
def _open_regular_file(base, fd, name, revision=None, *, buffering=-1):
    path = base / name
    first = os.stat(path, dir_fd=fd, follow_symlinks=False)
    if not _regular(first):
        raise ValueError("仅支持普通文件，链接和特殊文件受保护。")
    if revision is not None and _stamp(first) != revision:
        raise ValueError("文件自预览后已变化，请重新预览。")
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_BINARY", 0))
    with os.fdopen(os.open(path, flags, dir_fd=fd), "rb", buffering=buffering) as stream:
        current = os.fstat(stream.fileno())
        # On Windows path-based stat can synthesize executable mode bits from
        # the extension. Compare file identity here, full path metadata below.
        if (not _regular(current) or not os.path.samestat(first, current)
                or first.st_size != current.st_size or first.st_mtime_ns != current.st_mtime_ns):
            raise ValueError("文件已变化，请重新预览。")
        yield stream, first
        if _stamp(os.fstat(stream.fileno())) != _stamp(current):
            raise ValueError("文件已变化，请重新预览。")
    last = os.stat(path, dir_fd=fd, follow_symlinks=False)
    if _stamp(first) != _stamp(last) or not _regular(last):
        raise ValueError("文件已变化，请重新预览。")


def _read_file(base, fd, name, *, max_bytes=MAX_FILE, revision=None):
    with _open_regular_file(base, fd, name, revision) as (stream, first):
        if first.st_size > max_bytes:
            raise ValueError(f"仅支持 {max_bytes // 1024} KiB 以内的 UTF-8 文本。")
        data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("文件已变化，请重新预览。")
    return _text(data), _stamp(first)


def _read_binary(base, fd, name, *, max_bytes=MAX_RANGE_FILE, revision=None):
    with _open_regular_file(base, fd, name, revision) as (stream, first):
        if first.st_size > max_bytes:
            raise ValueError("文件超过可恢复快照的 8 MiB 上限。")
        data = stream.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("文件已变化，请重新预览。")
    return FileState(data, _stamp(first))


def _integer(value, low, high, field):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} 必须是 {low} 至 {high} 的整数。")
    return value


def _bounded_text(value, field):
    limit_kib = MAX_FILE // 1024
    if not isinstance(value, str) or "\x00" in value or len(value) > MAX_FILE:
        raise ValueError(f"{field} 必须是 {limit_kib} KiB 以内的 UTF-8 文本。")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValueError(f"{field} 含有无效的 Unicode 字符。") from exc
    if size > MAX_FILE:
        raise ValueError(f"{field} 必须是 {limit_kib} KiB 以内的 UTF-8 文本。")
    return value


def _match_lines(before, needle, limit=5):
    lines = []
    pos = before.find(needle)
    count = 0
    while pos >= 0:
        count += 1
        if len(lines) < limit:
            lines.append(before.count("\n", 0, pos) + 1)
        pos = before.find(needle, pos + 1)
    return count, lines


def _edit_content(before, edits):
    if not isinstance(edits, list) or not 1 <= len(edits) <= 32:
        raise ValueError("edits 必须包含 1 至 32 处替换。")
    # Chat editors commonly represent newlines as LF. In a uniformly CRLF
    # file, interpret those as logical newlines and preserve the file's format.
    rest = before.replace("\r\n", "")
    crlf = "\r\n" in before and "\n" not in rest and "\r" not in rest
    spans = []
    for index, edit in enumerate(edits, start=1):
        if not EDIT_ITEM.accepts(edit):
            raise ValueError(f"第 {index} 处编辑需要 old_text 和 new_text。")
        old = _bounded_text(edit["old_text"], "old_text")
        new = _bounded_text(edit["new_text"], "new_text")
        if not old:
            raise ValueError("old_text 必须包含待替换的原文。")
        if crlf:
            old = old.replace("\r\n", "\n").replace("\n", "\r\n")
            new = new.replace("\r\n", "\n").replace("\n", "\r\n")
        if old == new:
            raise ValueError(f"第 {index} 处新旧片段相同，没有改动。")
        first = before.find(old)
        if first < 0:
            lead = next((line.strip() for line in old.splitlines() if len(line.strip()) >= 4), "")
            hint = ""
            if lead:
                _, near = _match_lines(before, lead, limit=3)
                if near:
                    hint = f"（首行片段出现在第 {'、'.join(map(str, near))} 行附近）"
            raise ValueError(f"第 {index} 处找不到 old_text{hint}，请重新读取并核对原文。")
        if before.find(old, first + 1) >= 0:
            count, lines = _match_lines(before, old, limit=5)
            suffix = " 等" if count > len(lines) else ""
            raise ValueError(
                f"第 {index} 处 old_text 出现 {count} 次（第 {'、'.join(map(str, lines))}{suffix} 行），请补充可区分位置的上下文。"
            )
        spans.append((first, first + len(old), new))
    parts, end = [], 0
    for start, stop, new in sorted(spans):
        if start < end:
            raise ValueError("待编辑片段重叠，请将它们合并成一处改动。")
        parts.extend((before[end:start], new))
        end = stop
    parts.append(before[end:])
    return _bounded_text("".join(parts), "编辑后的内容")


def _diff(path, before, after, new_file):
    if before == after:
        return "新建空文件。" if new_file else "内容相同。"
    old = io.StringIO(before).readlines()
    new = io.StringIO(after).readlines()
    source = "/dev/null" if new_file else "a/" + path
    destination = "b/" + path
    # Bound work on large comparisons. Trim equal outer lines so a localized
    # edit still produces a reviewable hunk with the actual line numbers.
    if len(old) * len(new) > 4_000_000:
        common = min(len(old), len(new))
        first = 0
        while first < common and old[first] == new[first]:
            first += 1
        tail = 0
        while tail < common - first and old[-tail - 1] == new[-tail - 1]:
            tail += 1
        start = max(0, first - 3)
        old_end, new_end = len(old) - tail, len(new) - tail
        context = min(3, tail)
        lines = [f"--- {source}\n", f"+++ {destination}\n",
                 f"@@ -{start + 1},{old_end + context - start} "
                 f"+{start + 1},{new_end + context - start} @@\n"]
        lines.extend(" " + line for line in old[start:first])
        lines.extend("-" + line for line in old[first:old_end])
        lines.extend("+" + line for line in new[first:new_end])
        lines.extend(" " + line for line in old[old_end:old_end + context])
    else:
        lines = difflib.unified_diff(old, new, fromfile=source, tofile=destination)
    body = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                   for line in lines)
    return body


def _page(content, plan):
    byte_budget = min(MAX_READ, plan.limit_bytes)
    offset = plan.start - 1
    total_lines = content.count("\n") + int(bool(content) and not content.endswith("\n"))
    position = 0
    for _ in range(offset if offset < total_lines else 0):
        position = content.find("\n", position) + 1
    page_start = position
    used = 0
    selected = []
    byte_limit = False
    clipped_line = False
    for _ in range(min(plan.limit, total_lines - offset)):
        newline = content.find("\n", position)
        end = len(content) if newline < 0 else newline + 1
        # At least one byte per character. Keep even a multi-megabyte line's
        # temporary encoding bounded by the return budget plus one character.
        line = content[position:min(end, position + byte_budget - used + 1)]
        encoded = line.encode("utf-8")
        if used + len(encoded) > byte_budget:
            byte_limit = True
            if not selected:
                selected.append(encoded[:byte_budget].decode("utf-8", errors="ignore"))
                clipped_line = True
            break
        selected.append(line)
        used += len(encoded)
        position = end
    next_offset = offset + len(selected)
    more = next_offset < total_lines
    result = {"path": plan.path, "start": plan.start, "total_lines": total_lines,
              "text": "".join(selected), "byte_limit_reached": byte_limit,
              "line_truncated": clipped_line, "more_lines": more,
              "next_start": next_offset + 1 if more else None}
    if clipped_line:
        preceding_bytes = len(content[:page_start].encode("utf-8"))
        result["next_offset_bytes"] = preceding_bytes + len(selected[0].encode("utf-8"))
        result["version"] = _read_version(plan.revision)
    return result


def _byte_page(base, fd, name, plan):
    offset, limit = plan.offset_bytes, plan.limit_bytes
    with _open_regular_file(base, fd, name, plan.revision, buffering=0) as (stream, st):
        stream.seek(offset)
        # Look ahead at most three bytes to validate a code point crossing
        # the page boundary. Only characters entirely within the page are returned.
        count = min(limit + 3, st.st_size - offset)
        raw = stream.read(count)
        if len(raw) != count:
            raise ValueError("文件已变化，请重新预览。")
    page = raw[:limit]
    if offset and page and 0x80 <= page[0] < 0xc0:
        raise ValueError("offset_bytes 未指向有效的 UTF-8 字符开头。")
    try:
        text, used = codecs.utf_8_decode(page, "strict", offset + len(page) == st.st_size)
        if used < len(page):
            lead = page[used]
            width = 2 if lead < 0xe0 else (3 if lead < 0xf0 else 4)
            raw[used:used + width].decode("utf-8")
            if not used:
                raise ValueError(f"limit_bytes 太小，当前位置的字符至少需要 {width} 字节。")
    except UnicodeDecodeError as exc:
        raise ValueError("所选范围包含无效的 UTF-8 文本。") from exc
    if "\x00" in text:
        raise ValueError("所选范围含有二进制数据。")
    end = offset + used
    return {"path": plan.path, "offset_bytes": offset, "bytes_read": used, "total_bytes": st.st_size,
            "text": text, "next_offset_bytes": end if end < st.st_size else None,
            "eof": end == st.st_size, "version": _read_version(plan.revision)}


@dataclass(frozen=True)
class _Plan:
    tool: str
    path: str = "."
    start: int = 1
    limit: int = 200
    content: str = ""
    revision: tuple | None = None
    task: str = ""
    argv: tuple = ()
    program_identity: tuple = ()
    git_steps: tuple = ()
    original_digest: bytes = b""
    shell: str = ""
    timeout_seconds: int | None = None
    offset_bytes: int | None = None
    limit_bytes: int = MAX_READ
    parent_identity: tuple | None = None
    missing_parents: tuple = ()
    offset: int = 0
    raw: bytes | None = None
    restore_mode: int | None = None


@dataclass(frozen=True)
class _MovePlan:
    source: _Plan
    destination: _Plan
    tool: str = "move"


@dataclass(frozen=True)
class _UndoPlan:
    checkpoint_id: str
    current: tuple
    conflict: bool
    tool: str = "undo"


@dataclass(frozen=True)
class _ReadBatch:
    # Each entry retains its reviewed path, pinned plan or preview error.
    files: tuple


def _read_error(exc):
    if isinstance(exc, FileNotFoundError):
        return "文件或父目录不存在。"
    if isinstance(exc, OSError):
        return "无法访问此文件或父目录。"
    return str(exc)


_READ_FIELDS = READ_LINES.names | READ_BYTES.names
_BYTE_READ_FIELDS = READ_BYTES.names - {"path"}


def _read_args(args):
    if not isinstance(args, dict):
        raise ValueError("read 的 args 必须是对象。")
    extra = set(args) - _READ_FIELDS
    if extra:
        names = sorted(key for key in extra if isinstance(key, str) and re.fullmatch(r"[a-zA-Z0-9_]{1,32}", key))
        label = f"（{'、'.join(names[:4])}）" if names else ""
        raise ValueError(f"read 含未知参数{label}。按行使用 path、start、limit，按字节使用 path、offset_bytes、limit_bytes、version。")
    return args


def _read_plan(path, args):
    byte_mode = bool(_BYTE_READ_FIELDS.intersection(args))
    if byte_mode:
        if not READ_BYTES.accepts(args):
            raise ValueError("按字节读取需要 offset_bytes，可选 limit_bytes 和 version，不能与 start 或 limit 混用。")
        version = args.get("version")
        if "version" in args and (not isinstance(version, str) or not re.fullmatch("[0-9a-f]{64}", version)):
            raise ValueError("version 必须是上一页返回的版本。")
        offset = _integer(args["offset_bytes"], 0, MAX_RANGE_FILE, "offset_bytes")
        limit = _integer(args.get("limit_bytes", MAX_READ), 1, MAX_READ, "limit_bytes")
        return _Plan("read", path, offset_bytes=offset, limit_bytes=limit)
    start = _integer(args.get("start", 1), 1, MAX_RANGE_FILE + 1, "start")
    limit = _integer(args.get("limit", 200), 1, 1000, "limit")
    return _Plan("read", path, start, limit)


def first_invisible_character(value):
    """Return the first control, format, surrogate or line-separator character."""
    for char in value:
        if unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}:
            return char
    return None


def validate_command_text(value):
    if not isinstance(value, str) or len(value) > MAX_COMMAND:
        raise ValueError("command 必须是 4 KiB 以内的非空单行命令。")
    char = first_invisible_character(value)
    if char is not None:
        escaped = json.dumps(char, ensure_ascii=True)[1:-1]
        raise ValueError(f"命令中含有控制字符、不可见格式字符或换行 {escaped}（U+{ord(char):04X}）。")
    if not value.strip() or len(value.encode("utf-8")) > MAX_COMMAND:
        raise ValueError("command 必须是 4 KiB 以内的非空单行命令。")
    return value


def validate_command_timeout(value):
    return _integer(value, 1, MAX_COMMAND_TIMEOUT, "timeout_seconds")


def _system_shell():
    if POSIX:
        return "/bin/sh"
    import ctypes
    from ctypes import wintypes

    directory = ctypes.create_unicode_buffer(32768)
    get_system_dir = ctypes.WinDLL("kernel32", use_last_error=True).GetSystemDirectoryW
    get_system_dir.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    get_system_dir.restype = wintypes.UINT
    length = get_system_dir(directory, len(directory))
    if not 0 < length < len(directory):
        raise OSError("无法定位 Windows 系统命令解释器。")
    return str(Path(directory.value) / "cmd.exe")


# Run an isolated stdlib interpreter before entering the approved shell. This
# avoids Python preexec_fn in the threaded server. On POSIX the open descriptor
# pins the directory across renames. A Windows process holds its current
# directory while it verifies its identity and starts cmd.exe in that directory.
_ENTER_POSIX_DIRECTORY = """\
import os, sys
fd = int(sys.argv[1])
os.fchdir(fd)
os.close(fd)
shell, command = sys.argv[2:]
os.execv(shell, [shell, "-c", command])
"""
_ENTER_WINDOWS_DIRECTORY = """\
import os, subprocess, sys
device, inode, shell, command = sys.argv[1:]
cwd = os.stat(os.getcwd())
if (cwd.st_dev, cwd.st_ino) != (int(device), int(inode)):
    sys.exit("Working directory changed after approval.")
os.environ["COMSPEC"] = shell
args = '"' + shell + '" /d /s /c "' + command + '"'
sys.exit(subprocess.call(args, executable=shell))
"""


_PREPARE_DIRECT_DIRECTORY = """\
import os, subprocess, sys
fd, device, inode, program_device, program_inode, program_mtime, program_size = map(int, sys.argv[1:8])
if fd != -1:
    os.fchdir(fd)
    os.close(fd)
cwd = os.stat(os.getcwd())
if (cwd.st_dev, cwd.st_ino) != (device, inode):
    sys.exit("Working directory changed after approval.")
def check_program(path):
    program = os.stat(path)
    actual = (program.st_dev, program.st_ino, program.st_mtime_ns, program.st_size)
    if actual != (program_device, program_inode, program_mtime, program_size):
        sys.exit("Executable changed after approval.")
"""

_ENTER_DIRECT_DIRECTORY = _PREPARE_DIRECT_DIRECTORY + """\
argv = sys.argv[8:]
check_program(argv[0])
if os.name == "posix":
    os.execv(argv[0], argv)
sys.exit(subprocess.call(argv, executable=argv[0], shell=False))
"""

# One supervising process keeps the existing output limit, time limit and
# cancellation active across the entire Git-only chain.
_ENTER_GIT_DIRECTORY = _PREPARE_DIRECT_DIRECTORY + """\
import json
program, root_parent, encoded_steps = sys.argv[8:]
for name in ("GIT_DIR", "GIT_COMMON_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
             "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_EXEC_PATH"):
    os.environ.pop(name, None)
os.environ["GIT_CEILING_DIRECTORIES"] = root_parent
for args in json.loads(encoded_steps):
    check_program(program)
    code = subprocess.call([program, "--no-pager", *args], executable=program, shell=False)
    if code:
        sys.exit(code)
"""


def _program_identity(path):
    st = Path(path).stat()
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size


def legacy_task_command(argv):
    parts = tuple(argv)
    if parts and all(part and not any(ch.isspace() or ch in "\"'\\&|;<>()`$#*?[]" for ch in part) for part in parts):
        command = " ".join(parts)
    else:
        command = shlex.join(parts) if POSIX else subprocess.list2cmdline(list(parts))
    try:
        return validate_command_text(command)
    except ValueError:
        # Some valid legacy argv arrays cannot be expressed as a bounded,
        # single-line Shell request. Give them an opaque session-only key;
        # the server binds it to the original argv and displays that argv.
        raw = json.dumps(parts, ensure_ascii=True, separators=(",", ":")).encode("ascii")
        return "LOCALDESK_TASK_" + hashlib.sha256(raw).hexdigest()[:24]


def _task_argv(argv, root, *, direct=False):
    """Pin the reviewed program, independent of CreateProcess/exec search rules."""
    program = Path(argv[0])
    explicit = program.is_absolute() or "/" in argv[0] or (not POSIX and "\\" in argv[0])
    if not POSIX and (program.drive or program.root) and not program.is_absolute():
        raise ValueError("命名任务请使用完整路径、相对项目的路径或程序名称。")
    if explicit:
        candidates = [root / program]
    else:
        # An empty/relative PATH entry means the current working directory.
        # A bare command must refer to software installed outside the project.
        candidates = []
        for value in os.get_exec_path():
            directory = Path(value)
            if not directory.is_absolute():
                continue
            try:
                if directory.resolve().is_relative_to(root):
                    continue
            except (OSError, RuntimeError):
                continue
            candidates.append(directory / program)
    for candidate in candidates:
        possible = [candidate]
        if not POSIX and not candidate.suffix:
            extensions = (".exe",) if direct else (".exe", ".com", ".cmd", ".bat")
            possible = [candidate.with_suffix(ext) for ext in extensions]
        for path in possible:
            if (path.is_file() and os.access(path, os.X_OK)
                    and (explicit or not path.resolve().is_relative_to(root))):
                if direct:
                    resolved = path.resolve(strict=True)
                    if resolved.is_relative_to(root) or (not POSIX and resolved.suffix.casefold() != ".exe"):
                        continue
                    return (str(resolved), *argv[1:])
                return (str(path), *argv[1:])
    if direct:
        raise ValueError("找不到工作区之外可直接运行的程序。")
    raise ValueError("找不到命名任务的可执行程序。项目内程序请在任务配置中使用 ./ 相对路径。")


class Engine:
    def __init__(self, root: Path, tasks: dict[str, list[str]] | None = None):
        self.root = Path(root).resolve(strict=True)
        root_stat = self.root.stat()
        if not stat.S_ISDIR(root_stat.st_mode):
            raise ValueError("工作区必须是目录。")
        self._root_identity = (root_stat.st_dev, root_stat.st_ino)
        self.tasks = {}
        for name, argv in (tasks or {}).items():
            if (not isinstance(name, str) or not name.strip() or len(name) > 128
                    or not isinstance(argv, list) or not argv
                    or any(not isinstance(v, str) or "\x00" in v for v in argv)
                    or not argv[0]):
                raise ValueError("命名任务需要名称和非空的命令参数数组。")
            self.tasks[name] = tuple(argv)
        self._write_lock = threading.Lock()
        self._checkpoints = Checkpoints()

    @contextmanager
    def _directory(self, parts, *, missing=None):
        """Anchor POSIX lookups at an open directory, rejecting every linked ancestor."""
        if POSIX:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            fd = os.open(self.root, flags)
            try:
                st = os.fstat(fd)
                if (st.st_dev, st.st_ino) != self._root_identity:
                    raise ValueError("工作目录已变化，请重启 LocalDesk。")
                for index, part in enumerate(parts):
                    try:
                        next_fd = os.open(part, flags, dir_fd=fd)
                    except FileNotFoundError:
                        if missing is None:
                            raise
                        missing.extend(parts[index:])
                        break
                    os.close(fd)
                    fd = next_fd
                yield Path("."), fd
            finally:
                os.close(fd)
        else:
            base = self.root
            st = base.lstat()
            if _link(st) or (st.st_dev, st.st_ino) != self._root_identity:
                raise ValueError("工作目录已变化，请重启 LocalDesk。")
            for index, part in enumerate(parts):
                child = base / part
                try:
                    st = child.lstat()
                except FileNotFoundError:
                    if missing is None:
                        raise
                    missing.extend(parts[index:])
                    break
                if _link(st) or not stat.S_ISDIR(st.st_mode):
                    raise ValueError("父目录必须是普通目录。")
                base = child
            yield base, None

    def preview(self, request: dict):
        if not isinstance(request, dict) or set(request) != {"tool", "args"}:
            raise ValueError("请求必须只包含 tool 和 args。")
        tool, args = request["tool"], request["args"]
        if tool == "search":
            return search.prepare(args)
        if tool == "read":
            if isinstance(args, dict) and "files" in args:
                return self._preview_read_batch(args)
            args = _read_args(args)
            return self._preview_file_read(_read_plan(_relative(args.get("path")), args), args.get("version"))
        if not isinstance(tool, str) or tool not in TOOL_ARGS or tool in {"ask_user", "tool_help"}:
            raise ValueError("未知工具。")
        fields = TOOL_ARGS[tool]
        if not fields.accepts(args):
            if tool == "edit":
                raise ValueError("edit 需要 path 和 edits。每项使用 old_text 与 new_text，单处修改也写成一项。")
            raise ValueError(f"{tool} 参数格式错误或包含未知字段。请使用 {fields.signature()}。")
        if tool == "context":
            return ({"title": "读取项目概览", "detail": "列出根目录至多 32 项，摘取一份 README 的前 32 行（最多 3 KiB）。"
                     "没有可用的 README 时，只摘取一份项目清单里的名称和描述。"},
                    _Plan(tool))
        if tool == "command":
            command = validate_command_text(args.get("command"))
            cwd = _relative(args.get("cwd", "."), allow_root=True)
            timeout = None
            if "timeout_seconds" in args:
                timeout = validate_command_timeout(args["timeout_seconds"])
            shell = _system_shell()
            with self._directory(PurePosixPath(cwd).parts) as (base, fd):
                st = os.fstat(fd) if fd is not None else base.stat()
            options = "-c" if POSIX else "/d /s /c"
            detail = f"Shell  {shell} {options}\n工作目录  {cwd}\n时限  {timeout or TASK_TIMEOUT} 秒\n\n{command}"
            return ({"title": f"运行命令 · {cwd}", "detail": detail},
                    _Plan(tool, cwd, content=command, shell=shell, revision=(st.st_dev, st.st_ino),
                          timeout_seconds=timeout))
        if tool == "run":
            name = args.get("task")
            if not isinstance(name, str) or name not in self.tasks:
                raise ValueError("只能运行本机已配置的命名任务。")
            # JSON keeps argument boundaries, including empty strings, visible.
            argv = _task_argv(self.tasks[name], self.root)
            detail = json.dumps(argv, ensure_ascii=False, indent=2)
            return {"title": f"运行任务 · {name}", "detail": detail}, _Plan(tool, task=name, argv=argv)
        if tool == "move":
            return self._preview_move(args)
        if tool == "remove":
            return self._preview_remove(args["path"])
        path = _relative(args.get("path", "." if tool == "list" else None), tool == "list")
        parts = PurePosixPath(path).parts
        if tool == "list":
            limit = _integer(args.get("limit", MAX_ENTRIES), 1, MAX_ENTRIES, "limit")
            offset = _integer(args.get("offset", 0), 0, MAX_SCAN, "offset")
            with self._directory(parts):
                detail = f"按目录和名称排序，从第 {offset + 1} 项起列出至多 {limit} 项。"
                return {"title": f"列出目录 · {path}", "detail": detail}, _Plan(tool, path, limit=limit, offset=offset)
        missing = [] if tool == "write" else None
        with self._directory(parts[:-1], missing=missing) as (base, fd):
            if tool == "mkdir":
                try:
                    os.stat(base / parts[-1], dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    parent = os.fstat(fd) if fd is not None else base.stat()
                else:
                    raise ValueError("目标已存在，请选择新的目录名。")
                return ({"title": f"新建目录 · {path}", "detail": "在现有父目录中新建一个空目录。"},
                        _Plan(tool, path, revision=(parent.st_dev, parent.st_ino)))
            parent = os.fstat(fd) if fd is not None else base.stat()
            if missing:
                before, revision = "", None
            else:
                try:
                    before, revision = _read_file(base, fd, parts[-1])
                except FileNotFoundError:
                    if tool == "edit":
                        raise ValueError("edit 需要已存在的文本文件。") from None
                    before, revision = "", None
            if revision is not None and (not revision[2] & 0o222
                    or not os.access(base / parts[-1], os.W_OK, dir_fd=fd)):
                raise ValueError("文件为只读，请选择可写文件。")
        if tool == "edit":
            content = _edit_content(before, args["edits"])
            action = "替换片段"
        else:
            content = _bounded_text(args.get("content"), "content")
            action = "新建文件" if revision is None else "修改文件"
        detail = _diff(path, before, content, revision is None)
        if missing:
            detail = f"同时创建目录：{'/'.join(parts[:-1])}\n\n" + detail
        return ({"title": f"{action} · {path}", "detail": detail,
                 "hunks": diff_hunks(detail), "recoverable": True},
                _Plan(tool, path, content=content, revision=revision,
                      parent_identity=(parent.st_dev, parent.st_ino), missing_parents=tuple(missing or ()),
                      original_digest=hashlib.sha256(before.encode("utf-8")).digest()))

    def _state(self, path):
        parts = PurePosixPath(_relative(path)).parts
        missing = []
        with self._directory(parts[:-1], missing=missing) as (base, fd):
            if missing:
                return FileState(None, None)
            try:
                return _read_binary(base, fd, parts[-1])
            except FileNotFoundError:
                return FileState(None, None)

    def _published_state(self, path, expected):
        # A simultaneous external editor may win immediately after publication.
        # Keep our expected bytes but never bless its new identity for Undo.
        try:
            current = self._state(path)
            if current.data == expected:
                return current
        except (OSError, ValueError):
            pass
        return FileState(expected, ())

    def _preview_remove(self, path):
        path = _relative(path)
        parts = PurePosixPath(path).parts
        with self._directory(parts[:-1]) as (base, fd):
            state = _read_binary(base, fd, parts[-1])
            parent = os.fstat(fd) if fd is not None else base.stat()
            if not state.revision[2] & 0o222 or not os.access(base / parts[-1], os.W_OK, dir_fd=fd):
                raise ValueError("文件为只读，请选择可写文件。")
        self._checkpoints.require_space({path: state}, {path: FileState(None, None)})
        try:
            detail = _diff(path, _text(state.data), "", False)
        except ValueError:
            detail = f"删除普通文件（{len(state.data)} 字节）；本会话保留可恢复快照。"
        return ({"title": f"删除文件 · {path}", "detail": detail, "destructive": True,
                 "recoverable": True, "hunks": diff_hunks(detail)},
                _Plan("remove", path, revision=state.revision,
                      parent_identity=(parent.st_dev, parent.st_ino),
                      original_digest=hashlib.sha256(state.data).digest()))

    def _new_file_plan(self, path, data, *, current=None, mode=None):
        path = _relative(path)
        parts = PurePosixPath(path).parts
        missing = []
        with self._directory(parts[:-1], missing=missing) as (base, fd):
            parent = os.fstat(fd) if fd is not None else base.stat()
            if current is None:
                current = FileState(None, None) if missing else self._state(path)
            if current.data is None and not missing:
                try:
                    os.stat(base / parts[-1], dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise ValueError("目标已存在，请重新预览。")
        return _Plan("write", path, revision=current.revision, raw=data, restore_mode=mode,
                     parent_identity=(parent.st_dev, parent.st_ino), missing_parents=tuple(missing),
                     original_digest=hashlib.sha256(current.data or b"").digest())

    def _preview_move(self, args):
        src, dst = _relative(args["src"]), _relative(args["dst"])
        if src == dst:
            raise ValueError("src 和 dst 必须是不同路径。")
        _, source = self._preview_remove(src)
        before = self._state(src)
        if before.revision != source.revision:
            raise ValueError("源文件已变化，请重新预览。")
        target = self._state(dst)
        if target.data is not None:
            raise ValueError("移动目标已存在，不会覆盖。")
        destination = self._new_file_plan(dst, before.data, mode=before.mode)
        states = {src: before, dst: target}
        self._checkpoints.require_space(states, {src: FileState(None, None), dst: before})
        return ({"title": f"移动文件 · {src} → {dst}", "detail":
                 f"将 {src} 移动到 {dst}，不覆盖已有目标。\n{len(before.data)} 字节；本会话保留可恢复快照。",
                 "recoverable": True, "paths": [src, dst]}, _MovePlan(source, destination))

    def _unlink_file(self, plan):
        parts = PurePosixPath(plan.path).parts
        with self._directory(parts[:-1]) as (base, fd):
            parent = os.fstat(fd) if fd is not None else base.stat()
            if plan.parent_identity and plan.parent_identity != (parent.st_dev, parent.st_ino):
                raise ValueError("父目录自预览后已变化，请重新预览。")
            current = _read_binary(base, fd, parts[-1], revision=plan.revision)
            if hashlib.sha256(current.data).digest() != plan.original_digest:
                raise ValueError("文件自预览后已变化，请重新预览。")
            with self._directory(parts[:-1]) as (live_base, live_fd):
                live = os.fstat(live_fd) if live_fd is not None else live_base.lstat()
                if not os.path.samestat(live, parent) or _link(live):
                    raise ValueError("删除时父目录已变化，请重新预览。")
            if _stamp(os.stat(base / parts[-1], dir_fd=fd, follow_symlinks=False)) != current.revision:
                raise ValueError("文件自预览后已变化，请重新预览。")
            os.unlink(base / parts[-1], dir_fd=fd)

    def _execute_move(self, plan):
        src, dst = plan.source.path, plan.destination.path
        with self._write_lock:
            before = {src: self._state(src), dst: self._state(dst)}
            if before[src].revision != plan.source.revision or before[dst].data is not None:
                raise ValueError("移动源或目标自预览后已变化，请重新预览。")
            self._checkpoints.require_space(before, {src: FileState(None, None), dst: before[src]})
            created = self._commit_file(plan.destination, PurePosixPath(dst).parts)
            published = self._published_state(dst, before[src].data)
            try:
                self._unlink_file(plan.source)
            except BaseException:
                # Remove only the exact destination we just published.
                if published.revision and self._state(dst) == published:
                    self._restore_state(dst, FileState(None, None), published)
                self._cleanup_dirs(created)
                raise
            after = {src: FileState(None, None), dst: published}
            cp = self._checkpoints.record("move", before, after, created)
        return {"src": src, "dst": dst, "paths": [src, dst], "checkpoint_id": cp.id,
                "moved": True, "bytes_moved": len(before[src].data)}

    def attach_checkpoint_store(self, store):
        with self._write_lock:
            self._checkpoints.attach_store(store)

    def checkpoint_overview(self):
        with self._write_lock:
            return self._checkpoints.overview()

    def changed_files(self):
        with self._write_lock:
            return self._checkpoints.changed_files()

    def checkpoint_usage(self):
        with self._write_lock:
            return self._checkpoints.usage()

    def preview_undo(self, checkpoint_id):
        with self._write_lock:
            cp = self._checkpoints.get(checkpoint_id)
            current = {path: self._state(path) for path in cp.before}
            conflict = any(current[path] != expected for path, expected in cp.after.items())
            details, hunks = [], []
            for path, original in cp.before.items():
                try:
                    diff = _diff(path, _text(current[path].data or b""), _text(original.data or b""),
                                 current[path].data is None)
                except ValueError:
                    diff = f"恢复 {path} 的原始字节内容。"
                details.append(path + "\n" + diff)
                hunks.extend(dict(hunk, path=path) for hunk in diff_hunks(diff))
            if conflict:
                details.insert(0, "该文件在此次操作后又有新改动。请核对差异，确认后才会覆盖回退。")
            return ({"title": "撤销修改", "detail": "\n\n".join(details), "hunks": hunks,
                     "conflict": conflict, "paths": list(cp.before), "checkpoint_id": cp.id},
                    _UndoPlan(cp.id, tuple(current.items()), conflict))

    def _restore_state(self, path, desired, current):
        if desired.data is None:
            if current.data is not None:
                parts = PurePosixPath(path).parts
                with self._directory(parts[:-1]) as (base, fd):
                    parent = os.fstat(fd) if fd is not None else base.stat()
                plan = _Plan("remove", path, revision=current.revision,
                             parent_identity=(parent.st_dev, parent.st_ino),
                             original_digest=hashlib.sha256(current.data).digest())
                self._unlink_file(plan)
            return ()
        plan = self._new_file_plan(path, desired.data, current=current, mode=desired.mode)
        return self._commit_file(plan, PurePosixPath(path).parts)

    def _cleanup_dirs(self, dirs):
        for path, identity in reversed(dirs):
            parts = PurePosixPath(path).parts
            try:
                with self._directory(parts[:-1]) as (base, fd):
                    st = os.stat(base / parts[-1], dir_fd=fd, follow_symlinks=False)
                    if not _link(st) and stat.S_ISDIR(st.st_mode) and (st.st_dev, st.st_ino) == identity:
                        os.rmdir(base / parts[-1], dir_fd=fd)
            except OSError:
                pass

    def _execute_undo(self, plan):
        with self._write_lock:
            cp = self._checkpoints.get(plan.checkpoint_id)
            reviewed = dict(plan.current)
            if any(self._state(path) != state for path, state in reviewed.items()):
                raise ValueError("文件自撤销预览后又有变化，请重新预览。")
            restored = []
            try:
                # Inverse of move restores the source before removing its destination.
                for path, desired in cp.before.items():
                    created = self._restore_state(path, desired, reviewed[path])
                    published = (self._published_state(path, desired.data) if desired.data is not None
                                 else FileState(None, None))
                    restored.append((path, published, created))
            except BaseException:
                for path, published, created in reversed(restored):
                    # An external editor may have touched an earlier restored
                    # path while a later inverse step failed. Never erase it.
                    if self._state(path) == published:
                        self._restore_state(path, reviewed[path], published)
                        self._cleanup_dirs(created)
                raise
            actual = {path: self._state(path) for path in cp.before}
            self._checkpoints.reverted(cp, actual)
            self._cleanup_dirs(cp.created_dirs)
            return {"checkpoint_id": cp.id, "status": "reverted", "reverted_files": list(cp.before),
                    "changed_files": self._checkpoints.changed_files()}

    def _preview_file_read(self, plan, version):
        parts = PurePosixPath(plan.path).parts
        with self._directory(parts[:-1]) as (base, fd):
            st = os.stat(base / parts[-1], dir_fd=fd, follow_symlinks=False)
        if not _regular(st):
            raise ValueError("只可读取普通文件，链接和特殊文件受保护。")
        revision = _stamp(st)
        if version is not None and version != _read_version(revision):
            raise ValueError("文件在两次读取间已变化，请从 offset_bytes=0 重新读取并使用新版本。")
        if st.st_size > MAX_RANGE_FILE:
            raise ValueError("只可读取 8 MiB 以内的 UTF-8 文本。")
        if plan.offset_bytes is not None:
            if plan.offset_bytes > st.st_size:
                raise ValueError(f"offset_bytes 超过文件末尾（{st.st_size} 字节）。")
            detail = f"从字节偏移 {plan.offset_bytes} 起读取至多 {plan.limit_bytes} 字节。"
        else:
            detail = f"从第 {plan.start} 行起读取至多 {plan.limit} 行。"
        return {"title": f"读取文件 · {plan.path}", "detail": detail}, replace(plan, revision=revision)

    def _preview_read_batch(self, args):
        if not TOOL_ARGS["read"].accepts(args):
            raise ValueError("批量读取只接受 files 列表。")
        files = args["files"]
        if not isinstance(files, list) or not 1 <= len(files) <= 8:
            raise ValueError("files 应包含 1 至 8 项。")
        entries, details = [], []
        for item in files:
            request = _read_args({"path": item} if isinstance(item, str) else item)
            path = _relative(request.get("path"))
            if not _BYTE_READ_FIELDS.intersection(request):
                request = {"limit": 40, **request}
            plan = _read_plan(path, request)
            plan = replace(plan, limit_bytes=min(plan.limit_bytes, MAX_READ // len(files)))
            try:
                public, plan = self._preview_file_read(plan, request.get("version"))
                entries.append((path, plan, None))
                description = public["detail"]
            except (ValueError, OSError) as exc:
                error = _read_error(exc)
                entries.append((path, None, error))
                description = error
            details.append(f"{path} · {description}")
        return {"title": f"批量读取 · {len(files)} 项", "detail": "\n".join(details)}, _ReadBatch(tuple(entries))

    def bind_direct_command(self, plan):
        """Resolve a literal command to a program outside the selected workspace."""
        if plan.tool != "command":
            raise ValueError("只有临时命令可加入受信任命令。")
        argv = _task_argv(literal_argv(plan.content), self.root, direct=True)
        return replace(plan, argv=argv, program_identity=_program_identity(argv[0]))

    def bind_legacy_task(self, plan, argv):
        """Bind a session-scoped legacy --tasks entry for direct argv execution."""
        if plan.tool != "command":
            raise ValueError("只有命令请求可绑定会话任务。")
        resolved = _task_argv(tuple(argv), self.root)
        return replace(plan, argv=resolved, program_identity=_program_identity(resolved[0]))

    def legacy_task_rule(self, name, argv):
        command = validate_command_text(legacy_task_command(argv))
        _, plan = self.preview({"tool": "command", "args": {"command": command, "cwd": "."}})
        bound = self.bind_legacy_task(plan, argv)
        return {
            **self.command_rule(bound),
            "alias": name.strip()[:40],
            "source": "legacy_task",
        }

    def read_root_config(self, filename, *, max_bytes=64 * 1024):
        name = _relative(filename)
        if "/" in name:
            raise ValueError("仅支持读取项目根目录配置文件。")
        with self._directory(()) as (base, fd):
            return _read_file(base, fd, name, max_bytes=max_bytes)[0]

    def discover_commands(self):
        return discovery.discover_project_commands(self)

    def git_program(self):
        path, = _task_argv(("git",), self.root, direct=True)
        return path, _program_identity(path)

    def bind_git_command(self, plan, program, *, mode="write"):
        if plan.tool != "command" or os.pathsep in str(self.root.parent):
            raise ValueError("该请求不能按 Git 授权自动执行。")
        path, identity = program
        steps = git_commands(plan.content, windows=not POSIX, mode=mode)
        return replace(plan, argv=(path,), program_identity=identity, git_steps=steps)

    @staticmethod
    def command_rule(plan):
        return {"command": plan.content, "cwd": plan.path, "program": plan.argv[0],
                "program_identity": list(plan.program_identity), "directory_identity": list(plan.revision)}

    def execute(self, approval_state, *, cancel_event=None):
        plan = approval_state
        if isinstance(plan, _UndoPlan):
            return self._execute_undo(plan)
        if isinstance(plan, _MovePlan):
            return self._execute_move(plan)
        if isinstance(plan, search.SearchPlan):
            return search.execute(self, plan)
        if isinstance(plan, _ReadBatch):
            files = []
            for path, read_plan, error in plan.files:
                if read_plan is not None:
                    try:
                        files.append(self.execute(read_plan))
                        continue
                    except (ValueError, OSError) as exc:
                        error = _read_error(exc)
                files.append({"path": path, "error": error})
            return {"files": files, "read_count": sum("text" in item for item in files)}
        if not isinstance(plan, _Plan):
            raise ValueError("无效的操作预览。")
        if plan.tool == "context":
            return self._context()
        if plan.tool == "run":
            with self._directory(()):
                return {"task": plan.task, **_run_process(plan.argv, self.root)}
        parts = PurePosixPath(plan.path).parts
        if plan.tool == "command":
            with self._directory(parts) as (base, fd):
                st = os.fstat(fd) if fd is not None else base.stat()
                if (st.st_dev, st.st_ino) != plan.revision:
                    raise ValueError("工作目录自预览后已变化，请重新预览。")
                if plan.argv:
                    directory = -1 if fd is None else fd
                    identity = (directory, *plan.revision, *plan.program_identity)
                    if plan.git_steps:
                        args = [_ENTER_GIT_DIRECTORY, *map(str, identity), plan.argv[0],
                                str(self.root.parent), json.dumps(plan.git_steps)]
                    else:
                        args = [_ENTER_DIRECT_DIRECTORY, *map(str, identity), *plan.argv]
                    cwd, pass_fds = (base, ()) if fd is None else (None, (fd,))
                elif fd is not None:
                    args = [_ENTER_POSIX_DIRECTORY, str(fd), plan.shell, plan.content]
                    cwd, pass_fds = None, (fd,)
                else:
                    args = [_ENTER_WINDOWS_DIRECTORY, str(st.st_dev), str(st.st_ino),
                            plan.shell, plan.content]
                    cwd, pass_fds = base, ()
                timeout = plan.timeout_seconds or TASK_TIMEOUT
                result = _run_process([sys.executable, "-I", "-S", "-c", *args], cwd, command=True,
                                      timeout_seconds=timeout, cancel_event=cancel_event, pass_fds=pass_fds)
            return {"cwd": plan.path, "shell": "直接运行" if plan.argv else plan.shell,
                    "timeout_seconds": timeout, **result}
        if plan.tool == "list":
            with self._directory(parts) as (base, fd):
                listing = self._list(plan.path, fd if fd is not None else base, max_entries=MAX_SCAN)
            entries = listing["entries"]
            end = plan.offset + plan.limit
            if plan.offset or len(entries) > end or listing["truncated"]:
                listing["scan_truncated"] = listing["truncated"]
                listing["next_offset"] = end if end < len(entries) else None
                listing["offset"] = plan.offset
                listing["truncated"] |= listing["next_offset"] is not None
            listing["entries"] = entries[plan.offset:end]
            return listing
        if plan.tool in {"write", "edit", "remove"}:
            with self._write_lock:
                before = {plan.path: self._state(plan.path)}
                self._checkpoints.require_space(before, {plan.path: FileState(None if plan.tool == "remove"
                                                            else plan.content.encode("utf-8"), None)})
                if plan.tool == "remove":
                    self._unlink_file(plan)
                    after = {plan.path: FileState(None, None)}
                    created = ()
                else:
                    created = self._commit_file(plan, parts)
                    after = {plan.path: self._published_state(plan.path, plan.content.encode("utf-8"))}
                cp = self._checkpoints.record(plan.tool, before, after, created)
            result = {"path": plan.path, "checkpoint_id": cp.id, "paths": [plan.path],
                      **line_stats(before[plan.path].data, after[plan.path].data)}
            if plan.tool == "remove":
                result["deleted"] = True
            else:
                result["bytes_written"] = len(plan.content.encode("utf-8"))
            return result
        with self._directory(parts[:-1]) as (base, fd):
            if plan.tool == "mkdir":
                parent = os.fstat(fd) if fd is not None else base.stat()
                if plan.revision != (parent.st_dev, parent.st_ino):
                    raise ValueError("父目录自预览后已变化，请重新预览。")
                os.mkdir(base / parts[-1], 0o755, dir_fd=fd)
                return {"path": plan.path, "created": True}
            if plan.tool == "read":
                if plan.offset_bytes is not None:
                    return _byte_page(base, fd, parts[-1], plan)
                content, _ = _read_file(base, fd, parts[-1], max_bytes=MAX_RANGE_FILE, revision=plan.revision)
                return _page(content, plan)
        raise ValueError("无效的操作预览。")

    def _commit_file(self, plan, parts):
        prefix = parts[:len(parts) - 1 - len(plan.missing_parents)]
        with self._directory(prefix) as (base, fd), ExitStack() as opened:
            parent = os.fstat(fd) if fd is not None else base.stat()
            if plan.parent_identity != (parent.st_dev, parent.st_ino):
                raise ValueError("父目录自预览后已变化，请重新预览。")
            created = []
            try:
                for part in plan.missing_parents:
                    path = base / part
                    try:
                        os.mkdir(path, 0o755, dir_fd=fd)
                    except FileExistsError as exc:
                        raise ValueError("待创建的目录已存在，请重新预览。") from exc
                    st = os.stat(path, dir_fd=fd, follow_symlinks=False)
                    if _link(st) or not stat.S_ISDIR(st.st_mode):
                        raise ValueError("新建目录已变化，请重新预览。")
                    created.append((path, fd, st))
                    if fd is not None:
                        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                        opened.callback(os.close, fd)
                        child = os.fstat(fd)
                    else:
                        base = path
                        child = base.lstat()
                    if not os.path.samestat(st, child):
                        raise ValueError("新建目录已变化，请重新预览。")
                    parent = child
                self._write(plan, base, fd, parts, parent)
                paths = []
                for index, (_, _, original) in enumerate(created):
                    name = PurePosixPath(*parts[:len(prefix) + index + 1]).as_posix()
                    paths.append((name, (original.st_dev, original.st_ino)))
                return tuple(paths)
            except BaseException:
                # Roll back only our own directories while they are still empty.
                for path, parent_fd, original in reversed(created):
                    try:
                        if os.path.samestat(original, os.stat(path, dir_fd=parent_fd, follow_symlinks=False)):
                            os.rmdir(path, dir_fd=parent_fd)
                    except OSError:
                        pass
                raise

    def _context(self):
        try:
            with self._directory(()) as (base, fd):
                try:
                    listing = self._list(".", fd if fd is not None else base,
                                         max_scan=project_context.MAX_SCAN, max_entries=project_context.MAX_ENTRIES)
                except OSError:
                    listing = {"entries": [], "truncated": True}
                    warning = "根目录的名称列表暂时无法读取。"
                else:
                    warning = None
                result = project_context.collect_context(listing, lambda name: _read_file(base, fd, name)[0])
                result["agent_guide"] = None
                for name in ("AGENTS.md", "CLAUDE.md", "GEMINI.md", "CONTRIBUTING.md"):
                    try:
                        with _open_regular_file(base, fd, name) as (stream, st):
                            raw = stream.read(3 * 1024 + 4)
                        decoder = codecs.getincrementaldecoder("utf-8")("strict")
                        text = decoder.decode(raw[:3 * 1024], final=st.st_size <= 3 * 1024)
                        if "\x00" in text:
                            raise ValueError("项目规范含二进制数据。")
                        text, clipped = project_context._clip(text, 3 * 1024)
                    except FileNotFoundError:
                        continue
                    except (OSError, ValueError):
                        result["warnings"].append("部分项目规范无法读取。")
                        continue
                    if text.strip():
                        result["agent_guide"] = {"path": name, "text": text,
                                                 "truncated": clipped or st.st_size > len(raw[:3 * 1024])}
                        break
                if warning:
                    result["warnings"].append(warning)
                return result
        except (ValueError, OSError):
            result = project_context.empty_context()
            result["entries_truncated"] = True
            result["warnings"].append("工作目录已变化或暂时不可用。")
            return result

    @staticmethod
    def _list(path, directory, *, max_entries=MAX_ENTRIES, max_scan=MAX_SCAN, for_search=False):
        entries, truncated, scanned, skipped = [], False, 0, 0
        parent_parts = () if path in {"", "."} else PurePosixPath(path).parts
        with os.scandir(directory) as iterator:
            for index, entry in enumerate(iterator):
                if index >= max_scan:
                    truncated = True
                    break
                scanned += 1
                if _private_parts(parent_parts + (entry.name,)) or _invalid_name(entry.name):
                    continue
                try:
                    # Windows DirEntry stat caches omit the hard-link count.
                    st = (entry.stat(follow_symlinks=False) if POSIX
                          else os.stat(entry.path, follow_symlinks=False))
                except FileNotFoundError:
                    continue
                except OSError:
                    if not for_search:
                        raise
                    skipped += 1
                    continue
                is_dir = stat.S_ISDIR(st.st_mode)
                if _link(st) or not (is_dir or _regular(st)):
                    continue
                if len(entries) == max_entries:
                    truncated = True
                    break
                item = {"name": entry.name, "type": "dir" if is_dir else "file"}
                if for_search and not is_dir:
                    item["size"] = st.st_size
                entries.append(item)
        entries.sort(key=lambda item: (item["type"] != "dir", item["name"].casefold(), item["name"]))
        listing = {"path": path, "entries": entries, "truncated": truncated}
        if for_search:
            listing["scanned"] = scanned
            listing["skipped"] = skipped
        return listing

    def _write(self, plan, base, fd, parts, parent):
        target = base / parts[-1]
        tmp = base / (".localdesk-" + secrets.token_hex(16) + ".tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        tmp_fd = os.open(tmp, flags, mode=0o600, dir_fd=fd)
        at = {"src_dir_fd": fd, "dst_dir_fd": fd} if fd is not None else {}
        try:
            with os.fdopen(tmp_fd, "wb") as stream:
                stream.write(plan.raw if plan.raw is not None else plan.content.encode("utf-8"))
                stream.flush()
                mode = plan.restore_mode if plan.restore_mode is not None else (
                    stat.S_IMODE(plan.revision[2]) if plan.revision is not None else None)
                if mode is not None and POSIX:
                    os.fchmod(stream.fileno(), mode & 0o777)
                os.fsync(stream.fileno())
            # The open POSIX directory remains valid after a rename. Verify it
            # is still the approved pathname immediately before publishing.
            with self._directory(parts[:-1]) as (live_base, live_fd):
                live = os.fstat(live_fd) if live_fd is not None else live_base.lstat()
                if not os.path.samestat(live, parent) or _link(live):
                    raise ValueError("写入时父目录已变化，请重新预览。")
                if plan.revision is None:
                    # An exclusive link publishes a complete file without clobbering a new arrival.
                    try:
                        os.link(tmp, target, **at)
                    except FileExistsError as exc:
                        raise ValueError("目标文件已存在，请重新预览。") from exc
                else:
                    current = _read_binary(base, fd, parts[-1], max_bytes=MAX_RANGE_FILE)
                    if (current.revision != plan.revision or not os.access(target, os.W_OK, dir_fd=fd)
                            or hashlib.sha256(current.data).digest() != plan.original_digest):
                        raise ValueError("文件自预览后已变化，请重新预览。")
                    os.replace(tmp, target, **at)
        finally:
            try:
                os.unlink(tmp, dir_fd=fd)
            except FileNotFoundError:
                pass


def _kill_task(proc):
    if POSIX:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            # Darwin can report EPERM while the last process in a group is
            # exiting. Reap the leader and retry, preserving any live children.
            try:
                proc.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                if proc.poll() is None:
                    try:
                        proc.kill()
                    except PermissionError as exc:
                        if proc.poll() is None:
                            raise OSError(f"系统拒绝终止进程 {proc.pid}。") from exc
                return f"主进程已结束或收到停止信号，系统拒绝确认进程组 {proc.pid} 已全部停止。"
    else:
        if proc.poll() is None:
            taskkill = Path(_system_shell()).with_name("taskkill.exe")
            try:
                subprocess.run([str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=3, check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass
            proc.kill()


def _windows_job(proc):
    """Best-effort job ownership on Windows; a host job may forbid nesting."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        return None
    # Reopen the process through the public PID rather than private Popen handles.
    process = kernel.OpenProcess(0x0100 | 0x0001, False, proc.pid)  # SET_QUOTA | TERMINATE
    try:
        if process and kernel.AssignProcessToJobObject(job, process):
            return kernel, job
    finally:
        if process:
            kernel.CloseHandle(process)
    kernel.CloseHandle(job)
    return None


def _pipe_reader(pipe):
    """Return bytes for data, b"" for EOF, None when the pipe would block."""
    fd = pipe.fileno()
    if POSIX:
        os.set_blocking(fd, False)

        def read(size):
            try:
                return os.read(fd, size)
            except BlockingIOError:
                return None
    else:
        # os.set_blocking only supports Windows pipes in Python 3.12+.
        import ctypes
        import msvcrt
        from ctypes import wintypes

        peek = ctypes.WinDLL("kernel32", use_last_error=True).PeekNamedPipe
        peek.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
                         wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPDWORD]
        peek.restype = wintypes.BOOL
        handle = msvcrt.get_osfhandle(fd)

        def read(size):
            count = wintypes.DWORD()
            if not peek(handle, None, 0, None, ctypes.byref(count), None):
                err = ctypes.get_last_error()
                if err in (109, 232):  # ERROR_BROKEN_PIPE, ERROR_NO_DATA
                    return b""
                raise ctypes.WinError(err)
            return os.read(fd, min(size, count.value)) if count.value else None

    return read


def _trim_incomplete_utf8_tail(raw):
    # A live pipe read may split a multi-byte UTF-8 sequence at the end.
    tail = min(3, len(raw))
    for back in range(1, tail + 1):
        byte = raw[-back]
        if byte < 0x80:
            return raw
        if byte >= 0xc0:
            expected = 2 if byte < 0xe0 else 3 if byte < 0xf0 else 4
            return raw[:-back] if back < expected else raw
    return raw


def _command_output(raw, truncated, *, live=False):
    # A tail cut can begin partway through a UTF-8 code point.
    start = 0
    if truncated:
        while start < min(3, len(raw)) and 0x80 <= raw[start] < 0xc0:
            start += 1
    view = _trim_incomplete_utf8_tail(raw[start:]) if live else raw[start:]
    try:
        text = view.decode("utf-8")
    except UnicodeDecodeError:
        # Many Windows command-line programs still write the OEM code page.
        text = raw.decode("utf-8" if POSIX else "oem", errors="replace")
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_OUTPUT:
        return encoded[-MAX_OUTPUT:].decode("utf-8", errors="ignore"), True
    return text, truncated


def _run_process(argv, cwd, *, command=False, timeout_seconds=None, cancel_event=None, pass_fds=()):
    started = time.monotonic()
    on_output = getattr(cancel_event, "on_output", None)
    if cancel_event is not None and cancel_event.is_set():
        return {"exit_code": None, "timed_out": False, "cancelled": True,
                "output_truncated": False, "output": "", "duration_ms": 0}
    proc = subprocess.Popen(argv, cwd=cwd, shell=False, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0,
                            start_new_session=POSIX, pass_fds=pass_fds)
    output = bytearray()
    truncated = timed_out = cancelled = False
    deadline = started + (TASK_TIMEOUT if timeout_seconds is None else timeout_seconds)
    last_emit = 0.0
    dirty = False
    job = None
    cleanup_warning = None
    try:
        if not POSIX:
            job = _windows_job(proc)
        with proc.stdout as stream:
            read = _pipe_reader(stream)
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                chunk = read(8192) if read is not None else b""
                if chunk is None and proc.poll() is not None:
                    # The last write and process exit can occur between read and
                    # poll. Recheck the pipe after observing exit before deciding
                    # that a descendant is holding an otherwise empty pipe open.
                    chunk = read(8192)
                    if chunk is None:
                        truncated = True
                        break
                if chunk:
                    output.extend(chunk)
                    if len(output) > MAX_OUTPUT:
                        truncated = True
                        # Continue draining builds and tests so their actual exit
                        # status and last diagnostic lines are available.
                        del output[:-MAX_OUTPUT]
                    dirty = True
                    if on_output is not None:
                        now = time.monotonic()
                        if last_emit == 0.0 or now - last_emit >= 0.15:
                            last_emit = now
                            dirty = False
                            try:
                                on_output(*_command_output(bytes(output), truncated, live=True))
                            except Exception:
                                pass
                    continue
                if dirty and on_output is not None:
                    now = time.monotonic()
                    if now - last_emit >= 0.15:
                        last_emit = now
                        dirty = False
                        try:
                            on_output(*_command_output(bytes(output), truncated, live=True))
                        except Exception:
                            pass
                if chunk == b"":
                    # A process can close stdout and continue running. Keep
                    # polling it so that a later stop request stays responsive.
                    read = None
                    if proc.poll() is not None:
                        break
                delay = min(0.02, remaining)
                if cancel_event is not None:
                    cancel_event.wait(delay)
                else:
                    time.sleep(delay)
    finally:
        if job is not None:
            kernel, handle = job
            try:
                kernel.TerminateJobObject(handle, 1)
            finally:
                kernel.CloseHandle(handle)
        if (POSIX and (command or truncated or timed_out)) or proc.poll() is None:
            cleanup_warning = _kill_task(proc)
        proc.wait()
    if command and not POSIX and job is None and not cleanup_warning:
        cleanup_warning = "系统未允许工作台跟踪整个命令进程树，后台子进程的停止状态无法确认。"
    decoded, truncated = _command_output(bytes(output), truncated)
    result = {"exit_code": proc.returncode, "timed_out": timed_out,
              "output_truncated": truncated,
              "output": decoded,
              "duration_ms": max(0, int((time.monotonic() - started) * 1000))}
    if command:
        result["cancelled"] = cancelled
    if cleanup_warning:
        result["cleanup_warning"] = cleanup_warning
    return result
