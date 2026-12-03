#!/bin/zsh
set -eu

app_dir=${0:A:h}
if (( $# > 0 )) && [[ "$1" != --* ]]; then
    project_dir=$1
    shift
else
    project_dir=$(/usr/bin/osascript -e 'POSIX path of (choose folder with prompt "选择要在 Gemini 聊天里讨论的项目文件夹")') || exit 0
fi
exec /usr/bin/env python3 "$app_dir/gemini-local-desk.pyz" "$project_dir" "$@"
