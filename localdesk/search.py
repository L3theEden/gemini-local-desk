"""Bounded workspace searches. Re-running a page uses the current filesystem."""

import fnmatch
import io
import json
import os
import stat
from collections import deque
from dataclasses import dataclass
from pathlib import PurePosixPath

MAX_ENTRIES = 4096
MAX_PER_DIRECTORY = 1024
MAX_DIRECTORIES = 128
MAX_DEPTH = 24
MAX_FILES = 256
MAX_BYTES = 4 * 1024 * 1024
MAX_RESULT_BYTES = 24 * 1024
MAX_EXCERPT_BYTES = 512
GENERATED_DIRS = frozenset({"node_modules", "__pycache__", "target", "build", "dist", "vendor"})
FIELDS = {"find": {"path", "pattern", "offset", "limit"},
          "grep": {"path", "query", "glob", "case_sensitive", "offset", "limit"}}


@dataclass(frozen=True)
class SearchPlan:
    tool: str
    path: str
    pattern: str
    query: str
    case_sensitive: bool
    offset: int
    limit: int


def prepare(tool, args):
    from .engine import _integer, _relative
    if not isinstance(args, dict) or set(args) - FIELDS[tool]:
        raise ValueError("搜索参数格式不正确。")
    path = _relative(args.get("path", "."), allow_root=True)
    pattern = args.get("pattern" if tool == "find" else "glob", "*")
    if not isinstance(pattern, str) or not pattern or len(pattern.encode("utf-8")) > 256:
        raise ValueError("匹配模式必须是 1 至 256 字节的 glob。")
    if pattern.startswith("./"):
        pattern = pattern[2:]
    parts = pattern.split("/")
    if (len(parts) > 32 or any(p in ("", ".", "..") for p in parts)
            or any(ord(c) < 32 or c in ":\\\x7f" for c in pattern)):
        raise ValueError("glob 请使用搜索目录内的相对模式，分隔符为 /。")
    query = args.get("query", "")
    case = args.get("case_sensitive", True)
    if tool == "grep" and (not isinstance(query, str) or not 1 <= len(query.encode("utf-8")) <= 256
                           or any(c in query for c in "\n\r\x00")):
        raise ValueError("query 必须是 1 至 256 字节的单行固定文本。")
    if type(case) is not bool:
        raise ValueError("case_sensitive 必须是布尔值。")
    offset = _integer(args.get("offset", 0), 0, MAX_BYTES, "offset")
    limit = _integer(args.get("limit", 25), 1, 100, "limit")
    plan = SearchPlan(tool, path, pattern, query, case, offset, limit)
    detail = {"path": path, "offset": offset, "limit": limit}
    if tool == "find":
        title = f"查找文件或目录 · {path}"
        detail["pattern"] = pattern
    else:
        title = f"搜索文件正文 · {path}"
        detail.update(query=query, glob=pattern, case_sensitive=case)
    return {"title": title, "detail": json.dumps(detail, ensure_ascii=False, indent=2)}, plan


def _matches(parts, pattern):
    if len(pattern) == 1:
        return fnmatch.fnmatchcase(parts[-1], pattern[0])
    # Each candidate index points just past a matching prefix. Only a complete
    # ** component can consume zero or more path components.
    positions = {0}
    for glob in pattern:
        if not positions:
            return False
        if glob == "**":
            positions = range(min(positions), len(parts) + 1)
        else:
            positions = {i + 1 for i in positions if i < len(parts) and fnmatch.fnmatchcase(parts[i], glob)}
    return len(parts) in positions


def _line_hits(text, needle, case_sensitive):
    for number, raw in enumerate(io.StringIO(text), start=1):
        line = raw.rstrip("\r\n")
        searchable = line if case_sensitive else line.casefold()
        hit = searchable.find(needle)
        if hit < 0:
            continue
        end = hit + len(needle)
        if not case_sensitive and len(searchable) != len(line):
            # Case folding can expand one character, e.g. ß to ss. Convert both
            # boundaries back to actual file columns before choosing the excerpt.
            folded_end = 0
            left = None
            for index, character in enumerate(line):
                folded_end += len(character.casefold())
                if left is None and folded_end > hit:
                    left = index
                if folded_end >= end:
                    hit, end = left, index + 1
                    break
        left = max(0, hit - 32)
        excerpt = line[left:end + 64].encode("utf-8")[:MAX_EXCERPT_BYTES].decode("utf-8", errors="ignore")
        yield {"line": number, "column": hit + 1, "text": excerpt, "excerpt_column": left + 1,
               "line_truncated": left > 0 or left + len(excerpt) < len(line)}


class _Walk:
    def __init__(self, engine, plan):
        self.engine = engine
        self.plan = plan
        self.scanned = self.skipped = self.directories = self.files = self.bytes = 0
        self.ignored = 0
        self.limits = set()

    def entries(self):
        from .engine import _link, _regular
        root = PurePosixPath(self.plan.path)
        if root.parts:
            try:
                with self.engine._directory(root.parts[:-1]) as (base, fd):
                    st = os.stat(base / root.name, dir_fd=fd, follow_symlinks=False)
            except OSError as exc:
                raise ValueError("搜索起点无法访问。") from exc
            if _regular(st):
                self.scanned = 1
                yield root, (root.name,), "file", st.st_size
                return
            if _link(st) or not stat.S_ISDIR(st.st_mode):
                raise ValueError("搜索起点必须是工作区内的普通目录或文件。")

        queue = deque([(root, ())])
        while queue:
            if self.scanned >= MAX_ENTRIES or self.directories >= MAX_DIRECTORIES:
                self.limits.add("entries" if self.scanned >= MAX_ENTRIES else "directories")
                return
            current, relative = queue.popleft()
            self.directories += 1
            bound = min(MAX_PER_DIRECTORY, MAX_ENTRIES - self.scanned)
            try:
                with self.engine._directory(current.parts) as (base, fd):
                    listing = self.engine._list(current.as_posix(), fd if fd is not None else base,
                                                max_scan=bound, max_entries=bound, for_search=True)
            except (ValueError, OSError) as exc:
                if current == root:
                    raise ValueError("搜索起点无法访问。") from exc
                self.skipped += 1
                continue
            self.scanned += listing["scanned"]
            self.skipped += listing["skipped"]
            if listing["truncated"]:
                self.limits.add("entries" if self.scanned >= MAX_ENTRIES else "directory_entries")
            for entry in listing["entries"]:
                child = current / entry["name"]
                parts = relative + (entry["name"],)
                if len(child.as_posix()) > 1024 or len(child.parts) > 64:
                    self.limits.add("path_length")
                    continue
                yield child, parts, entry["type"], entry.get("size", 0)
                if entry["type"] == "dir":
                    if entry["name"].casefold() in GENERATED_DIRS:
                        self.ignored += 1
                    elif len(parts) < MAX_DEPTH:
                        queue.append((child, parts))
                    else:
                        self.limits.add("depth")

    def hits(self):
        from .engine import MAX_FILE, _read_file
        plan = self.plan
        pattern = plan.pattern.split("/")
        needle = plan.query if plan.case_sensitive else plan.query.casefold()
        for path, parts, kind, size in self.entries():
            if not _matches(parts, pattern):
                continue
            if plan.tool == "find":
                yield {"path": path.as_posix(), "type": kind}
                continue
            if kind != "file":
                continue
            if size > MAX_FILE:
                self.skipped += 1
                continue
            if self.files >= MAX_FILES or self.bytes + size > MAX_BYTES:
                self.limits.add("files" if self.files >= MAX_FILES else "read_bytes")
                return
            self.files += 1
            self.bytes += size  # charge even when decoding fails
            try:
                with self.engine._directory(path.parts[:-1]) as (base, fd):
                    text, _ = _read_file(base, fd, path.name, max_bytes=size)
            except (ValueError, OSError):
                self.skipped += 1
                continue
            for match in _line_hits(text, needle, plan.case_sensitive):
                yield {"path": path.as_posix(), **match}


def execute(engine, plan):
    walk = _Walk(engine, plan)
    page = []
    used = 2
    next_offset = None
    for index, match in enumerate(walk.hits()):
        if index < plan.offset:
            continue
        size = len(json.dumps(match, ensure_ascii=False).encode("utf-8")) + 2
        if len(page) == plan.limit or used + size > MAX_RESULT_BYTES:
            next_offset = plan.offset + len(page)
            break
        page.append(match)
        used += size
    return {"path": plan.path, "matches": page, "offset": plan.offset,
            "next_offset": next_offset, "scan_truncated": bool(walk.limits),
            "scan_limits": sorted(walk.limits), "scanned_entries": walk.scanned, "skipped": walk.skipped,
            "ignored_directories": walk.ignored}
