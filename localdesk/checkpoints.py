"""Bounded, process-local recovery records. File access stays in Engine."""

from __future__ import annotations

import difflib
import secrets
import stat
from dataclasses import dataclass


MAX_CHECKPOINT_BYTES = 32 * 1024 * 1024
MAX_CHECKPOINTS = 1024


@dataclass(frozen=True)
class FileState:
    data: bytes | None
    revision: tuple | None

    @property
    def mode(self):
        return None if not self.revision else stat.S_IMODE(self.revision[2])


@dataclass
class Checkpoint:
    id: str
    tool: str
    before: dict
    after: dict
    created_dirs: tuple = ()
    undone: bool = False
    cost: int = 0


def line_stats(before, after):
    old = (before or b"").decode("utf-8", errors="replace").splitlines()
    new = (after or b"").decode("utf-8", errors="replace").splitlines()
    # Avoid quadratic matching for pathological generated files.
    if len(old) * len(new) > 4_000_000:
        start = 0
        while start < min(len(old), len(new)) and old[start] == new[start]:
            start += 1
        tail = 0
        while tail < min(len(old), len(new)) - start and old[-tail - 1] == new[-tail - 1]:
            tail += 1
        return {"added": len(new) - start - tail, "removed": len(old) - start - tail}
    added = removed = 0
    for tag, i, j, x, y in difflib.SequenceMatcher(None, old, new, autojunk=True).get_opcodes():
        if tag != "equal":
            removed += j - i
            added += y - x
    return {"added": added, "removed": removed}


def diff_hunks(text):
    """Parse our own unified diff into line-numbered, inert display data."""
    import re
    hunks, current = [], None
    old = new = 0
    for line in text.splitlines():
        header = re.fullmatch(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@.*", line)
        if header:
            old, new = map(int, header.groups())
            current = {"old_start": old, "new_start": new, "lines": []}
            hunks.append(current)
        elif current is not None and line[:1] in {" ", "+", "-"}:
            kind = {" ": "context", "+": "add", "-": "remove"}[line[0]]
            current["lines"].append({"kind": kind, "old_lineno": None if kind == "add" else old,
                                     "new_lineno": None if kind == "remove" else new, "text": line[1:]})
            old += kind != "add"
            new += kind != "remove"
    return hunks


class Checkpoints:
    def __init__(self, budget=MAX_CHECKPOINT_BYTES):
        self.budget = budget
        self.used = 0
        self.records = {}
        self.baseline = {}
        self.head = {}
        self._stats_cache = {}
        self.store = None

    def attach_store(self, store):
        """Persist records to disk and replay what a previous process left."""
        from . import checkpoint_store
        return checkpoint_store.attach(self, store)

    def require_space(self, before, after):
        cost = sum(len(state.data or b"") for states in (before, after) for state in states.values())
        # Empty files still consume record, path and fingerprint memory.
        cost += 256 + sum(256 + len(path.encode("utf-8")) for path in before)
        active = sum(1 for cp in self.records.values() if not cp.undone)
        if active >= MAX_CHECKPOINTS:
            raise ValueError("当前工作区已达到 1024 项活动文件快照上限，请撤销旧快照或重启工作台后继续修改。")
        if self.used + cost > self.budget:
            raise ValueError("当前工作区的 32 MiB 撤销快照预算已用完，请撤销旧快照或重启工作台后继续修改。")
        return cost

    def record(self, tool, before, after, created_dirs=()):
        cost = self.require_space(before, after)
        checkpoint = Checkpoint(secrets.token_urlsafe(18), tool, before, after, tuple(created_dirs), cost=cost)
        self.records[checkpoint.id] = checkpoint
        self.used += cost
        for path, state in before.items():
            self.baseline.setdefault(path, state)
        self.head.update(after)
        if self.store is not None:
            from . import checkpoint_store
            checkpoint_store.persist_record(self, checkpoint)
        return checkpoint

    def get(self, key):
        if not isinstance(key, str) or key not in self.records or self.records[key].undone:
            raise ValueError("这项修改已撤销或快照不属于当前会话。")
        return self.records[key]

    def reverted(self, checkpoint, actual):
        checkpoint.undone = True
        if self.store is not None:
            from . import checkpoint_store
            checkpoint_store.persist_undo(self, checkpoint.id)
        self.used = max(0, self.used - checkpoint.cost)
        checkpoint.cost = 0
        # Retain path keys for overview/timeline display while releasing stored file buffers.
        checkpoint.before = {path: None for path in checkpoint.before}
        checkpoint.after = {}
        self.head.update(actual)
        # Restoring bytes publishes a new inode. Earlier steps in a reverse
        # rollback chain must compare against that verified restored identity.
        for prior in self.records.values():
            if prior.undone:
                continue
            for path, restored in actual.items():
                expected = prior.after.get(path)
                if expected and expected.data == restored.data and expected.mode == restored.mode:
                    prior.after[path] = restored
        active_paths = {path for cp in self.records.values() if not cp.undone for path in cp.before}
        for path in list(actual):
            if path in active_paths:
                continue
            first = self.baseline.get(path)
            current = self.head.get(path)
            if first is not None and current is not None and first.data == current.data and first.mode == current.mode:
                self.baseline.pop(path, None)
                self.head.pop(path, None)
                for key in [k for k in self._stats_cache if k[0] == path]:
                    self._stats_cache.pop(key, None)

    def overview(self):
        return [{"id": cp.id, "checkpoint_id": cp.id, "tool": cp.tool,
                 "paths": list(cp.before), "undone": cp.undone}
                for cp in self.records.values()]

    def usage(self):
        active = sum(1 for cp in self.records.values() if not cp.undone)
        return {"used_bytes": self.used, "budget_bytes": self.budget,
                "count": active, "max_count": MAX_CHECKPOINTS}

    def changed_files(self):
        result = []
        for path, first in self.baseline.items():
            current = self.head[path]
            if first.data == current.data and first.mode == current.mode:
                continue
            cache_key = (path, first.revision, current.revision)
            stats = self._stats_cache.get(cache_key)
            if stats is None:
                stats = line_stats(first.data, current.data)
                self._stats_cache[cache_key] = stats
            ids = [cp.id for cp in self.records.values() if path in cp.before and not cp.undone]
            result.append({"path": path, **stats,
                           "checkpoint_ids": ids, "checkpoint_id": ids[-1] if ids else None})
        return result
