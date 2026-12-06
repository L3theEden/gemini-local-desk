"""Subprocess plumbing for trusted commands: spawn, stream, stop and decode.

Extracted from the engine so the tool surface and the process mechanics can
evolve separately; every name keeps its engine alias for existing callers.
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path


POSIX = os.name == "posix"
MAX_OUTPUT = 32 * 1024
TASK_TIMEOUT = 30


def system_shell():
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


def kill_task(proc):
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
            taskkill = Path(system_shell()).with_name("taskkill.exe")
            try:
                subprocess.run([str(taskkill), "/PID", str(proc.pid), "/T", "/F"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=3, check=False)
            except (OSError, subprocess.TimeoutExpired):
                pass
            proc.kill()


def windows_job(proc):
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


def pipe_reader(pipe):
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


def trim_incomplete_utf8_tail(raw):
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


def command_output(raw, truncated, *, live=False):
    # A tail cut can begin partway through a UTF-8 code point.
    start = 0
    if truncated:
        while start < min(3, len(raw)) and 0x80 <= raw[start] < 0xc0:
            start += 1
    view = trim_incomplete_utf8_tail(raw[start:]) if live else raw[start:]
    try:
        text = view.decode("utf-8")
    except UnicodeDecodeError:
        # Many Windows command-line programs still write the OEM code page.
        text = raw.decode("utf-8" if POSIX else "oem", errors="replace")
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_OUTPUT:
        return encoded[-MAX_OUTPUT:].decode("utf-8", errors="ignore"), True
    return text, truncated


def run_process(argv, cwd, *, command=False, timeout_seconds=None, cancel_event=None, pass_fds=()):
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
            job = windows_job(proc)
        with proc.stdout as stream:
            read = pipe_reader(stream)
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
                                on_output(*command_output(bytes(output), truncated, live=True))
                            except Exception:
                                pass
                    continue
                if dirty and on_output is not None:
                    now = time.monotonic()
                    if now - last_emit >= 0.15:
                        last_emit = now
                        dirty = False
                        try:
                            on_output(*command_output(bytes(output), truncated, live=True))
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
            cleanup_warning = kill_task(proc)
        proc.wait()
    if command and not POSIX and job is None and not cleanup_warning:
        cleanup_warning = "系统未允许工作台跟踪整个命令进程树，后台子进程的停止状态无法确认。"
    decoded, truncated = command_output(bytes(output), truncated)
    result = {"exit_code": proc.returncode, "timed_out": timed_out,
              "output_truncated": truncated,
              "output": decoded,
              "duration_ms": max(0, int((time.monotonic() - started) * 1000))}
    if command:
        result["cancelled"] = cancelled
    if cleanup_warning:
        result["cleanup_warning"] = cleanup_warning
    return result
