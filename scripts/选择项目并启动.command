#!/bin/zsh
set -eu

app_dir=${0:A:h}
python_bin=""
for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3 2>/dev/null || true)"; do
    if [[ -n "$candidate" && -x "$candidate" ]] && "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
        python_bin=$candidate
        break
    fi
done

if [[ -z "$python_bin" ]]; then
    echo "未找到 Python 3.9 或更高版本。请先通过 Homebrew（brew install python）或 python.org 安装 Python 3.9+。" >&2
    read -r "?按回车键关闭窗口…"
    exit 1
fi

if (( $# > 0 )) && [[ "$1" != --* ]]; then
    project_dir=$1
    shift
else
    default_dir=$("$python_bin" -I -c '
import json, pathlib
try:
    items = json.loads((pathlib.Path.home() / ".gemini-local-desk" / "recent.json").read_text("utf-8"))
    if isinstance(items, list) and items and isinstance(items[0], dict):
        raw = items[0].get("path")
        if isinstance(raw, str) and raw:
            p = pathlib.Path(raw)
            if p.is_absolute() and p.is_dir():
                print(str(p.parent))
except Exception:
    pass
' 2>/dev/null || true)
    if [[ -n "$default_dir" && -d "$default_dir" ]]; then
        project_dir=$(/usr/bin/osascript -e 'on run argv' -e 'POSIX path of (choose folder with prompt "选择要在 Gemini 聊天里讨论的项目文件夹" default location (POSIX file (item 1 of argv)))' -e 'end run' -- "$default_dir") || exit 0
    else
        project_dir=$(/usr/bin/osascript -e 'POSIX path of (choose folder with prompt "选择要在 Gemini 聊天里讨论的项目文件夹")') || exit 0
    fi
fi

exec "$python_bin" "$app_dir/gemini-local-desk.pyz" "$project_dir" "$@"
