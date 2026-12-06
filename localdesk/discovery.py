"""Read-only discovery of literal project verification commands."""

import json
import re

from .allowlist import literal_argv

MAX_DISCOVERED = 16
_MAX_CONFIG_BYTES = 64 * 1024
_MAKE_TARGET = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]{0,31})\s*:(?!=)")
_BACKTICK_SPAN = re.compile(r"`([^`\r\n]{2,256})`")
_MARKDOWN_CLEAN = re.compile(r"(\*\*|__|\[|\]\([^)]*\)|`)")
_PREFERRED_NPM_SCRIPTS = ("test", "check", "lint", "typecheck", "build")


def _clean_alias(text, fallback=""):
    cleaned = _MARKDOWN_CLEAN.sub("", text or "").strip(" \t-:：·|")
    cleaned = " ".join(cleaned.split())
    if not cleaned:
        cleaned = fallback
    return cleaned[:40]


def _from_agents_md(text):
    candidates = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not (line.startswith("|") and line.endswith("|")):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 2 or all(set(cell) <= {"-", ":", " "} for cell in cells):
            continue
        label = _clean_alias(cells[0])
        for cell in cells[1:]:
            for match in _BACKTICK_SPAN.finditer(cell):
                snippet = match.group(1).strip()
                candidates.append((snippet, label))
    return candidates


def _from_package_json(text):
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if not isinstance(data, dict) or not isinstance(data.get("scripts"), dict):
        return []
    scripts = data["scripts"]
    ordered = [name for name in _PREFERRED_NPM_SCRIPTS if name in scripts]
    ordered.extend(name for name in scripts if name not in ordered)
    candidates = []
    for name in ordered[:10]:
        body = scripts.get(name)
        if not isinstance(name, str) or not isinstance(body, str):
            continue
        alias = _clean_alias(f"npm: {name}")
        if name == "test":
            candidates.append(("npm test", alias))
        candidates.append((f"npm run {name}", alias))
        candidates.append((body.strip(), alias))
    return candidates


def _from_pyproject_toml(text, has_tests_dir):
    candidates = []
    lowered = text.lower()
    if "[tool.pytest" in lowered or "pytest" in lowered:
        candidates.append(("pytest -q", "Pytest 测试"))
    if has_tests_dir:
        candidates.append(("python3 -m unittest discover -s tests -v", "Python 单元测试"))
        candidates.append(("python -m unittest discover -s tests -v", "Python 单元测试"))
    if "[tool.ruff" in lowered:
        candidates.append(("ruff check .", "Ruff 代码检查"))
    if "[tool.mypy" in lowered:
        candidates.append(("mypy .", "Mypy 类型检查"))
    return candidates


def _from_makefile(text):
    candidates = []
    for line in text.splitlines():
        match = _MAKE_TARGET.match(line)
        if not match:
            continue
        target = match.group(1)
        if target.startswith((".", "_")) or target.upper() == "PHONY":
            continue
        candidates.append((f"make {target}", _clean_alias(f"Make: {target}")))
        if len(candidates) >= 8:
            break
    return candidates


def _from_justfile(text):
    candidates = []
    for line in text.splitlines():
        match = _MAKE_TARGET.match(line)
        if not match:
            continue
        target = match.group(1)
        if target.startswith((".", "_")):
            continue
        candidates.append((f"just {target}", _clean_alias(f"Just: {target}")))
        if len(candidates) >= 8:
            break
    return candidates


def _from_cargo_toml(_text):
    return [("cargo test", "Cargo 测试"), ("cargo check", "Cargo 检查")]


def _from_go_mod(_text):
    return [("go test ./...", "Go 测试")]


def discover_project_commands(engine):
    """Return safe, unbound candidate rules resolvable on the local host."""
    raw_candidates = []
    entries = set()
    try:
        listing = engine.execute(engine.preview({"tool": "list", "args": {"path": ".", "limit": 200}})[1])
        entries = {(item["name"], item["type"]) for item in listing.get("entries", ())}
    except (OSError, ValueError):
        return []

    def read_optional(filename):
        if (filename, "file") not in entries:
            return None
        try:
            return engine.read_root_config(filename, max_bytes=_MAX_CONFIG_BYTES)
        except (OSError, ValueError):
            return None

    agents_md = read_optional("AGENTS.md")
    if agents_md:
        raw_candidates.extend(_from_agents_md(agents_md))
    package_json = read_optional("package.json")
    if package_json:
        raw_candidates.extend(_from_package_json(package_json))
    pyproject = read_optional("pyproject.toml")
    has_tests_dir = ("tests", "dir") in entries
    if pyproject or has_tests_dir:
        raw_candidates.extend(_from_pyproject_toml(pyproject or "", has_tests_dir))
    makefile = read_optional("Makefile")
    if makefile:
        raw_candidates.extend(_from_makefile(makefile))
    justfile = read_optional("justfile") or read_optional("Justfile")
    if justfile:
        raw_candidates.extend(_from_justfile(justfile))
    cargo_toml = read_optional("Cargo.toml")
    if cargo_toml:
        raw_candidates.extend(_from_cargo_toml(cargo_toml))
    go_mod = read_optional("go.mod")
    if go_mod:
        raw_candidates.extend(_from_go_mod(go_mod))

    seen = set()
    discovered = []
    for command_text, alias in raw_candidates:
        try:
            normalized = " ".join(literal_argv(command_text))
        except ValueError:
            continue
        if (normalized, ".") in seen:
            continue
        try:
            _, plan = engine.preview({"tool": "command", "args": {"command": normalized, "cwd": "."}})
            bound = engine.bind_direct_command(plan)
        except (OSError, ValueError):
            continue
        seen.add((normalized, "."))
        discovered.append({
            "command": normalized,
            "cwd": ".",
            "program": bound.argv[0],
            "alias": _clean_alias(alias, normalized[:40]),
            "source": "discovered",
        })
        if len(discovered) >= MAX_DISCOVERED:
            break
    return discovered
