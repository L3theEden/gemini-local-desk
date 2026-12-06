"""Private on-disk checkpoint objects: an append-only manifest plus content blobs.

The manifest holds one JSON event per live checkpoint. Undo compacts the file
by removing that event, so a reload only ever replays live records and the
blob set matches what recovery actually needs. Cross-process access follows
the same lock-file discipline as the trusted-command store.
"""

import hashlib
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from .checkpoints import Checkpoint, Checkpoints, FileState, MAX_CHECKPOINT_BYTES


_FLAGS = (getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
          | getattr(os, "O_BINARY", 0))
_BLOB_PREFIX_LEN = 2


def _owned(info):
    mode = info.st_mode
    return stat.S_ISREG(mode) and not mode & 0o077 \
        and getattr(info, "st_uid", -1) in (-1, os.getuid())


class CheckpointStore:
    """Content-addressed blob directory with a locked JSONL manifest."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.manifest = self.directory / "manifest.jsonl"
        self.blobs = self.directory / "blobs"
        self.warning = None

    def _ensure(self):
        for path in (self.directory, self.blobs):
            try:
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
                if path.stat().st_mode & 0o077:
                    raise OSError("目录权限异常。")
            except OSError:
                self.warning = "无法访问本机快照存储目录。"
                raise

    @contextmanager
    def _locked(self):
        self._ensure()
        lock_path = self.directory / "manifest.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | _FLAGS, 0o600)
        with os.fdopen(fd, "r+b") as lock:
            if not _owned(os.fstat(lock.fileno())):
                raise OSError("快照锁文件不安全。")
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _blob_path(self, digest):
        return self.blobs / digest[:_BLOB_PREFIX_LEN] / digest

    def write_blob(self, data):
        digest = hashlib.sha256(data).hexdigest()
        blob = self._blob_path(digest)
        if blob.is_file():
            return digest
        # pathlib's mkdir(mode=...) only applies to the deepest level, so the
        # owned ancestors are created explicitly before the shard directory.
        self._ensure()
        blob.parent.mkdir(mode=0o700, exist_ok=True)
        if blob.parent.stat().st_mode & 0o077:
            raise OSError("快照目录权限异常。")
        fd, temporary = tempfile.mkstemp(prefix=".blob-", dir=blob.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                if os.name == "posix":
                    os.fchmod(stream.fileno(), 0o600)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, blob)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return digest

    def read_blob(self, digest):
        if not isinstance(digest, str) or len(digest) != 64:
            return None
        try:
            blob = self._blob_path(digest)
            info = blob.lstat()
            if not _owned(info) or info.st_size > MAX_CHECKPOINT_BYTES:
                return None
            return blob.read_bytes()
        except OSError:
            return None

    def append(self, event):
        raw = (json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with self._locked():
            fd = os.open(self.manifest, os.O_WRONLY | os.O_CREAT | os.O_APPEND | _FLAGS, 0o600)
            with os.fdopen(fd, "ab") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())

    def read_events(self):
        try:
            raw = self.manifest.read_bytes()
        except FileNotFoundError:
            return []
        except OSError:
            self.warning = "无法读取本机快照记录。"
            return []
        events = []
        for line in raw.splitlines():
            try:
                event = json.loads(line.decode("utf-8"))
                if isinstance(event, dict) and isinstance(event.get("id"), str):
                    events.append(event)
                    continue
                raise ValueError("无效事件。")
            except (ValueError, UnicodeError, TypeError, RecursionError):
                self.warning = "部分本机快照记录已损坏，恢复时跳过。"
        return events

    def compact(self, events):
        """Atomically replace the manifest with the surviving live events."""
        payload = b"".join((json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
                           for event in events)
        with self._locked():
            fd, temporary = tempfile.mkstemp(prefix=".manifest-", dir=self.directory)
            try:
                with os.fdopen(fd, "wb") as stream:
                    if os.name == "posix":
                        os.fchmod(stream.fileno(), 0o600)
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.manifest)
            finally:
                Path(temporary).unlink(missing_ok=True)

    def collect_blobs(self):
        digests = set()
        if not self.blobs.is_dir():
            return digests
        for shard in self.blobs.iterdir():
            if shard.is_dir():
                for blob in shard.iterdir():
                    if blob.is_file():
                        digests.add(blob.name)
        return digests


def _serialize_files(store, states):
    """File metadata plus a content-addressed blob reference for live bytes."""
    serialized = {}
    for path, state in states.items():
        digest = store.write_blob(state.data) if isinstance(state.data, bytes) else None
        serialized[path] = {"data": digest,
                            "revision": list(state.revision) if state.revision is not None else None}
    return serialized


def _deserialize_state(entry):
    revision = tuple(entry["revision"]) if entry.get("revision") is not None else None
    return FileState(None, revision)


def _event_for(store, checkpoint):
    return {"event": "record", "id": checkpoint.id, "tool": checkpoint.tool,
            "created_dirs": list(checkpoint.created_dirs),
            "before": _serialize_files(store, checkpoint.before),
            "after": _serialize_files(store, checkpoint.after)}


def attach(checkpoints, store):
    """Bind persistence to a live Checkpoints instance and replay stored records."""
    checkpoints.store = store
    for event in store.read_events():
        try:
            before = {path: _deserialize_state(entry) for path, entry in event.get("before", {}).items()}
            after = {path: _deserialize_state(entry) for path, entry in event.get("after", {}).items()}
            created = tuple(event.get("created_dirs") or ())
            checkpoint = Checkpoint(event["id"], event.get("tool", ""), before, after, created)
            checkpoint.cost = 0
            # Data only exists in blobs; load it back for live records.
            for states, source in ((before, event.get("before", {})), (after, event.get("after", {}))):
                for path, entry in source.items():
                    digest = entry.get("data")
                    if isinstance(digest, str):
                        data = store.read_blob(digest)
                        if data is None:
                            raise ValueError("快照内容缺失。")
                        states[path] = FileState(data, states[path].revision)
            cost = sum(len(state.data or b"") for states in (before, after) for state in states.values())
            cost += 256 + sum(256 + len(path.encode("utf-8")) for path in before)
            if checkpoints.used + cost > checkpoints.budget:
                store.warning = "本机快照记录超出预算，已恢复最近的记录。"
                break
            checkpoint.cost = cost
            checkpoints.records[checkpoint.id] = checkpoint
            checkpoints.used += cost
            for path, state in before.items():
                checkpoints.baseline.setdefault(path, state)
            checkpoints.head.update(after)
        except (ValueError, TypeError, RecursionError, OSError):
            store.warning = store.warning or "部分本机快照记录无法恢复，已跳过。"
            continue
    _collect_garbage(checkpoints, store)
    return checkpoints


def persist_record(checkpoints, checkpoint):
    store = getattr(checkpoints, "store", None)
    if store is None:
        return
    try:
        store.append(_event_for(store, checkpoint))
    except OSError:
        store.warning = "本机快照保存失败，本次修改仅保留在内存中。"


def persist_undo(checkpoints, undone_id):
    """Drop the undone record's event; memory stays authoritative for the rest."""
    store = getattr(checkpoints, "store", None)
    if store is None:
        return
    try:
        survivors = [event for event in store.read_events() if event.get("id") != undone_id]
        store.compact(survivors)
        _collect_garbage(checkpoints, store)
    except OSError:
        store.warning = "无法更新本机快照记录，撤销仅对本次进程生效。"


def _collect_garbage(checkpoints, store):
    try:
        referenced = set()
        for event in store.read_events():
            for entry in ({**event.get("before", {}), **event.get("after", {})}.values()):
                digest = entry.get("data")
                if isinstance(digest, str):
                    referenced.add(digest)
        for digest in store.collect_blobs() - referenced:
            blob = store._blob_path(digest)
            if blob.is_file():
                blob.unlink(missing_ok=True)
            shard = blob.parent
            try:
                shard.rmdir()
            except OSError:
                pass
    except OSError:
        store.warning = store.warning or "无法清理本机快照存储。"
