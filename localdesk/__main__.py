import argparse
import sys
import webbrowser
from pathlib import Path

from . import __version__
from .desktop import DesktopBridge
from .engine import Engine
from .protocol import decode
from .relay import DEFAULT_ALLOWLIST, save_allowlist
from .server import DeskServer


def seed_default_allowlist(path):
    """Create the user-level allowlist with safe defaults on first launch.

    An existing file is never touched, so deleting entries keeps them deleted;
    deleting the whole file restores the defaults on the next launch.
    """
    if path.exists():
        return False
    try:
        save_allowlist(path, list(DEFAULT_ALLOWLIST))
    except OSError as exc:
        # A read-only home should not block the workbench; runtime list
        # mutations will surface the same error when attempted.
        print(f"命令白名单默认文件写入失败：{exc}", file=sys.stderr)
        return False
    return True


def main():
    # Keep launch output readable by UTF-8 log readers and GUI launchers on Windows.
    if not sys.stdout.isatty() and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="gemini-local-desk", description="在浏览器中打开项目的本地工具工作台")
    parser.add_argument("workspace", type=Path, help="允许文件工具访问的项目目录")
    parser.add_argument("--tasks", type=Path, metavar="FILE", help="本机命名任务 JSON 文件")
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
        allowlist_path = Path.home() / ".gemini-local-desk" / "allowlist.json"
        seed_default_allowlist(allowlist_path)
        engine = Engine(root, tasks)
        server = DeskServer(engine, root, tasks, args.port, allowlist_path=allowlist_path)
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(2, f"启动失败：{exc}\n")
    desktop = DesktopBridge(server)
    with server:
        url = f"{server.origin}/#{server.token}"
        print(f"Gemini Local Desk {__version__}\n工作区  {root}\n{url}\n按 Ctrl+C 结束会话。", flush=True)
        if not args.no_browser:
            try:
                if not webbrowser.open(url):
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
