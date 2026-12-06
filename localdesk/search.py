"""Bounded workspace searches. Re-running a page uses the current filesystem."""

import fnmatch
import heapq
import io
import json
import os
import stat
from collections import deque
from dataclasses import dataclass
from pathlib import PurePosixPath

from .tool_contract import TOOL_ARGS

MAX_ENTRIES = 4096
MAX_PER_DIRECTORY = 1024
MAX_DIRECTORIES = 128
# A name-only search reads directory metadata, never file bodies. Large Java
# workspaces can have thousands of package directories across their modules.
NAME_MAX_ENTRIES = 65_536
NAME_MAX_PER_DIRECTORY = 4_096
NAME_MAX_DIRECTORIES = 16_384
MAX_DEPTH = 24
MAX_FILES = 512
MAX_BYTES = 8 * 1024 * 1024
MAX_RESULT_BYTES = 24 * 1024
MAX_EXCERPT_BYTES = 512
GENERATED_DIRS = frozenset({"node_modules", "__pycache__", "target", "build", "dist", "vendor"})


def _gitignore_dirs(engine):
    """Extract directory-name ignore rules from root .gitignore when present.

    Returns (recursive_dirs, root_only_dirs) in casefolded form. Only entries
    explicitly ending with '/' are treated as directory ignores so root binary
    names (e.g. 'app' or 'server') never hide source subdirectories.
    """
    try:
        info = os.lstat(engine.root / ".gitignore")
    except OSError:
        return frozenset(), frozenset()
    if not stat.S_ISREG(info.st_mode):
        return frozenset(), frozenset()
    try:
        text = engine.read_root_config(".gitignore", max_bytes=64 * 1024)
    except (OSError, ValueError):
        return frozenset(), frozenset()
    recursive, root_only = set(), set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        if negated:
            line = line[1:].strip()
        if not line.endswith("/"):
            continue
        anchored = line.startswith("/")
        cleaned = line.lstrip("/").rstrip("/")
        if not cleaned or "/" in cleaned or any(ch in cleaned for ch in "*?[]"):
            continue
        key = cleaned.casefold()
        if negated:
            recursive.discard(key)
            root_only.discard(key)
        elif anchored:
            root_only.add(key)
        else:
            recursive.add(key)
    return frozenset(recursive), frozenset(root_only)


@dataclass(frozen=True)
class SearchPlan:
    mode: str
    path: str
    pattern: str
    query: str
    case_sensitive: bool
    offset: int
    limit: int


def prepare(args):
    from .engine import _integer, _relative
    if not TOOL_ARGS["search"].accepts(args):
        raise ValueError("搜索参数格式不正确。")
    path = _relative(args.get("path", "."), allow_root=True)
    mode = args.get("mode", "name")
    if mode not in ("name", "content", "glob"):
        raise ValueError("mode 必须是 name（名称）、content（正文）或 glob（路径模式）。")
    if mode == "glob" and ("glob" not in args or "query" in args):
        raise ValueError("glob 模式需要 glob 参数，请把路径模式写在 glob 中。")
    pattern = args.get("glob", "*")
    if not isinstance(pattern, str) or not pattern or len(pattern.encode("utf-8")) > 256:
        raise ValueError("匹配模式必须是 1 至 256 字节的 glob。")
    if pattern.startswith("./"):
        pattern = pattern[2:]
    parts = pattern.split("/")
    if (len(parts) > 32 or any(p in ("", ".", "..") for p in parts)
            or any(ord(c) < 32 or c in ":\\\x7f" for c in pattern)):
        raise ValueError("glob 请使用搜索目录内的相对模式，分隔符为 /。")
    query = args.get("query", "")
    case = args.get("case_sensitive", mode == "glob")
    if mode != "glob" and (not isinstance(query, str) or not 1 <= len(query.encode("utf-8")) <= 256
                            or any(c in query for c in "\n\r\x00")):
        raise ValueError("query 必须是 1 至 256 字节的单行固定文本。")
    if type(case) is not bool:
        raise ValueError("case_sensitive 必须是布尔值。")
    offset = _integer(args.get("offset", 0), 0, MAX_BYTES, "offset")
    limit = _integer(args.get("limit", 25), 1, 100, "limit")
    plan = SearchPlan(mode, path, pattern, query, case, offset, limit)
    detail = {"path": path, "offset": offset, "limit": limit, "mode": mode, "case_sensitive": case, "glob": pattern}
    if mode == "glob":
        title = f"查找文件或目录 · {path}"
    else:
        title = f"查找名称 · {path}" if mode == "name" else f"搜索文件正文 · {path}"
        detail["query"] = query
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


def _may_match_below(parts, pattern):
    # A basename glob applies at every depth. For rooted globs we can skip
    # branches with an incompatible prefix without opening the directory.
    if len(pattern) == 1:
        return True
    for part, glob in zip(parts, pattern):
        if glob == "**":
            return True
        if not fnmatch.fnmatchcase(part, glob):
            return False
    return len(parts) < len(pattern)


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
        self.max_entries, self.max_per_directory, self.max_directories = (
            (NAME_MAX_ENTRIES, NAME_MAX_PER_DIRECTORY, NAME_MAX_DIRECTORIES) if plan.mode == "name"
            else (MAX_ENTRIES, MAX_PER_DIRECTORY, MAX_DIRECTORIES))
        self.fold_glob = not plan.case_sensitive
        self.pattern = (plan.pattern.casefold() if self.fold_glob else plan.pattern).split("/")
        self.scanned = self.skipped = self.directories = self.files = self.bytes = 0
        self.ignored = 0
        gi_recursive, gi_root = _gitignore_dirs(engine) if plan.mode == "content" else (frozenset(), frozenset())
        self.ignored_dirs = GENERATED_DIRS | gi_recursive
        self.ignored_root_dirs = gi_root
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
                yield root, (root.name.casefold() if self.fold_glob else root.name,), "file", st.st_size
                return
            if _link(st) or not stat.S_ISDIR(st.st_mode):
                raise ValueError("搜索起点必须是工作区内的普通目录或文件。")

        queue = deque([(root, ())])
        while queue:
            if self.scanned >= self.max_entries:
                self.limits.add("entries")
                return
            current, relative = queue.popleft()
            self.directories += 1
            bound = min(self.max_per_directory, self.max_entries - self.scanned)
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
                self.limits.add("entries" if self.scanned >= self.max_entries else "directory_entries")
            for entry in listing["entries"]:
                child = current / entry["name"]
                name = entry["name"]
                parts = relative + (name.casefold() if self.fold_glob else name,)
                if len(child.as_posix()) > 1024 or len(child.parts) > 64:
                    self.limits.add("path_length")
                    continue
                yield child, parts, entry["type"], entry.get("size", 0)
                if entry["type"] == "dir":
                    folded = name.casefold()
                    if folded in self.ignored_dirs or (not current.parts and folded in self.ignored_root_dirs):
                        self.ignored += 1
                    elif not _may_match_below(parts, self.pattern):
                        continue
                    elif len(parts) >= MAX_DEPTH:
                        self.limits.add("depth")
                    elif self.directories + len(queue) >= self.max_directories:
                        self.limits.add("directories")
                    else:
                        queue.append((child, parts))

    def candidates(self):
        for path, parts, kind, size in self.entries():
            if self.plan.pattern == "*" or _matches(parts, self.pattern):
                yield path, kind, size

    def name_matches(self):
        plan = self.plan
        needle = plan.query if plan.case_sensitive else plan.query.casefold()
        for path, kind, _ in self.candidates():
            name = path.name if plan.case_sensitive else path.name.casefold()
            if needle not in name:
                continue
            if name == needle:
                rank = 0
            elif kind == "file" and name.rpartition(".")[0] == needle:
                rank = 1
            elif name.startswith(needle):
                rank = 2
            else:
                rank = 3
            display = path.as_posix()
            yield rank, display.casefold(), display, kind

    def hits(self):
        from .engine import MAX_FILE, _read_file
        plan = self.plan
        if plan.mode == "name":
            # Rank across the whole bounded scan, retaining only enough paths
            # for this page plus one to detect whether another page exists.
            needed = min(plan.offset + plan.limit + 1, self.max_entries)
            for _rank, _folded, display, kind in heapq.nsmallest(needed, self.name_matches()):
                yield {"path": display, "type": kind}
            return
        needle = plan.query if plan.case_sensitive else plan.query.casefold()
        for path, kind, size in self.candidates():
            if plan.mode == "glob":
                yield {"path": path.as_posix(), "type": kind}
                continue
            if kind != "file":
                continue
            if size > MAX_FILE:
                self.skipped += 1
                continue
            if self.files >= MAX_FILES:
                self.limits.add("files")
                return
            if self.bytes + size > MAX_BYTES:
                self.limits.add("read_bytes")
                if self.bytes >= MAX_BYTES:
                    return
                continue  # A later, smaller file can still fit.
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
    result = {"path": plan.path, "matches": page, "offset": plan.offset,
              "next_offset": next_offset, "scan_truncated": bool(walk.limits),
              "scan_limits": sorted(walk.limits), "scanned_entries": walk.scanned, "skipped": walk.skipped,
              "ignored_directories": walk.ignored, "mode": plan.mode, "scanned_directories": walk.directories}
    if plan.mode == "glob":
        result["glob"] = plan.pattern
    else:
        result["query"] = plan.query
    if plan.mode == "name" and walk.limits:
        result["scan_hint"] = (f"名称搜索已扫描 {walk.directories} 个目录、{walk.scanned} 个条目，结果可能不完整。"
                               "可将 path 指向具体模块或源码目录，或在 glob 中限定目录前缀。")
    return result
