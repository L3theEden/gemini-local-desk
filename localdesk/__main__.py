import argparse
import hashlib
import os
import sys
import webbrowser
from pathlib import Path

from . import __version__
from .desktop import DesktopBridge
from .engine import Engine
from .protocol import decode
from .server import DeskServer


def workspace_allowlist_path(root):
    key = hashlib.sha256(os.fsencode(os.path.normcase(root))).hexdigest()
    return Path.home() / ".gemini-local-desk" / "allowlists" / (key + ".json")


def _hydrate_macos_path():
    """Ensure GUI/double-click macOS launches can locate Homebrew and user toolchains."""
    if sys.platform != "darwin":
        return
    current = os.environ.get("PATH", "")
    parts = [item for item in current.split(os.pathsep) if item]
    seen = set(parts)
    home = Path.home()
    extras = (
        Path("/opt/homebrew/bin"),
        Path("/opt/homebrew/sbin"),
        Path("/usr/local/bin"),
        home / ".local" / "bin",
        home / ".cargo" / "bin",
    )
    prefix = []
    for directory in extras:
        text = str(directory)
        if text not in seen and directory.is_dir():
            prefix.append(text)
            seen.add(text)
    if prefix:
        os.environ["PATH"] = os.pathsep.join(prefix + parts)


def main():
    _hydrate_macos_path()
    # Keep launch output readable by UTF-8 log readers and GUI launchers on Windows.
    if not sys.stdout.isatty() and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="gemini-local-desk", description="在浏览器中打开项目的本地工具工作台")
    parser.add_argument("workspace", type=Path, help="允许文件工具访问的项目目录")
    parser.add_argument("--tasks", type=Path, metavar="FILE", help="兼容旧版：将任务 JSON 映射为本次会话受信任命令")
    parser.add_argument("--port", type=int, default=0, help="本机端口，默认自动分配")
    parser.add_argument("--no-browser", action="store_true", help="只打印连接地址")
    parser.add_argument("--version", action="version", version=__version__)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port 需要 0 至 65535 之间的整数")
    try:
        root = args.workspace.expanduser().resolve(strict=True)
        if not root.is_dir():
            raise ValueError("工作区必须是目录")
        tasks = {}
        if args.tasks:
            with args.tasks.expanduser().open("rb") as config:
                data = config.read(65537)
            if len(data) > 65536:
                raise ValueError("任务配置超过 64 KiB")
            tasks = decode(data.decode("utf-8-sig"))
            if not isinstance(tasks, dict):
                raise ValueError("任务配置必须是任务名到参数数组的 JSON 对象")
            print("提示：--tasks 参数已软废弃，已自动映射为本次会话的受信任命令。", file=sys.stderr)
        engine = Engine(root, tasks)
        server = DeskServer(engine, root, tasks, args.port, allowlist_path=workspace_allowlist_path(root),
                            state_dir=Path.home() / ".gemini-local-desk")
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(2, f"启动失败：{exc}\n")
    desktop = DesktopBridge(server)
    with server:
        url = f"{server.origin}/#{server.token}"
        print(f"Gemini Local Desk {__version__}\n工作区  {root}\n{url}\n按 Ctrl+C 结束会话。", flush=True)
        if not args.no_browser:
            try:
                if not webbrowser.open(server.launch_url()):
                    server.diagnostics.record("server", "browser_open_failed")
            except webbrowser.Error:
                server.diagnostics.record("server", "browser_open_failed")
                print("请手动打开上面的完整地址。", file=sys.stderr)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            desktop.close()


if __name__ == "__main__":
    main()
