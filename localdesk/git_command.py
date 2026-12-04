"""Parse Git-only commands for direct execution without a shell."""

import re
import shlex


_SHELL_OPERATORS = frozenset("&|;<>()`$#*?[]")
_GLOBAL_OPTIONS = frozenset({
    "-v", "--version", "-h", "--help", "-P", "--no-pager", "--no-replace-objects",
    "--no-lazy-fetch", "--no-optional-locks", "--no-advice", "--literal-pathspecs",
    "--glob-pathspecs", "--noglob-pathspecs", "--icase-pathspecs",
})
_CONFIG_READ_ACTIONS = frozenset({"--get", "--get-all", "--get-regexp", "--get-urlmatch", "--list", "-l"})
_CONFIG_READ_OPTIONS = frozenset({
    "--local", "--worktree", "--global", "--system", "--show-origin", "--show-scope",
    "--name-only", "--null", "-z", "--includes", "--no-includes", "--fixed-value",
})
_COMMAND_HELPERS = frozenset({"filter-branch", "filter-repo", "remote-ext", "submodule--helper"})
_UNSUPPORTED = "自动执行只支持独立的 Git 命令，或仅由 Git 命令组成的 && 链。"
_EXPLICIT_REVIEW = "这条 Git 命令涉及配置修改或外部命令，请单独审批。"
_WINDOWS_VARIABLE = re.compile(r"%[A-Za-z_][A-Za-z0-9_]*%")


def _segments(text, *, windows):
    # Track quotes in the original spelling so a literal '&&' cannot become a
    # separator after its quotes are removed by shlex.
    result, start, index, quote = [], 0, 0, ""
    while index < len(text):
        char = text[index]
        if windows and char == "%" and quote != "'" and _WINDOWS_VARIABLE.match(text, index):
            raise ValueError(_UNSUPPORTED)
        if char == "\\" and quote != "'" and (not windows or text[index:index + 2] == '\\"'):
            if windows:
                # Windows and POSIX interpret this pair differently. Leave the
                # original command available for normal approval.
                raise ValueError(_UNSUPPORTED)
            index += 2
            continue
        if quote:
            if char == quote:
                quote = ""
            elif quote == '"' and char in "$`":
                raise ValueError(_UNSUPPORTED)
        elif char in "\"'":
            quote = char
        elif text.startswith("&&", index):
            result.append(text[start:index])
            index += 2
            start = index
            continue
        elif (char in _SHELL_OPERATORS or windows and char == "^"
              or char == "~" and (index == start or text[index - 1].isspace())):
            raise ValueError(_UNSUPPORTED)
        index += 1
    if quote:
        raise ValueError(_UNSUPPORTED)
    result.append(text[start:])
    return result


def _config_lookup(args):
    if args and args[0] in {"get", "list"}:
        return True
    actions = 0
    for arg in args:
        if arg == "--":
            break
        if arg in _CONFIG_READ_ACTIONS:
            actions += 1
        elif arg.startswith("-") and arg not in _CONFIG_READ_OPTIONS:
            return False
    return actions == 1


def _has_exec_option(args, long, short):
    for arg in args:
        if arg == "--":
            return False
        if arg.startswith("--"):
            if long.startswith(arg.split("=", 1)[0]):
                return True  # Git can accept unambiguous long-option prefixes.
        elif arg.startswith("-") and short in arg[1:]:
            return True
    return False


def _check_subcommand(name, args):
    first_operand = next((arg for arg in args if not arg.startswith("-")), "")
    if (name in _COMMAND_HELPERS
            or name == "config" and not _config_lookup(args)
            or (name, first_operand) in {("submodule", "foreach"), ("bisect", "run")}
            or name == "rebase" and _has_exec_option(args, "--exec", "x")
            or name == "difftool" and _has_exec_option(args, "--extcmd", "x")
            or name == "grep" and _has_exec_option(args, "--open-files-in-pager", "O")):
        raise ValueError(_EXPLICIT_REVIEW)


def git_commands(text, *, windows=False):
    """Return Git argument vectors, omitting the program word from each step."""
    if not isinstance(text, str) or any(char in text for char in "\0\r\n"):
        raise ValueError(_UNSUPPORTED)
    commands = []
    for segment in _segments(text, windows=windows):
        words = shlex.shlex(segment, posix=True)
        words.whitespace_split = True
        words.commenters = ""
        if windows:
            words.escape = ""  # Preserve Windows path separators.
        args = tuple(words)
        if not args or (args[0].casefold() not in {"git", "git.exe"} if windows else args[0] != "git"):
            raise ValueError(_UNSUPPORTED)
        for index, option in enumerate(args[1:], 1):
            if not option.startswith("-"):
                _check_subcommand(option, args[index + 1:])
                break
            if option not in _GLOBAL_OPTIONS:
                raise ValueError("自动执行的 Git 命令不能修改全局调用参数，请单独审批。")
        commands.append(args[1:])
    return tuple(commands)
