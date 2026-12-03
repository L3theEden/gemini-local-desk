"""Collect a small set of attributed facts for the first turn of a project chat."""

import configparser
import io
import json
import re

try:
    import tomllib
except ImportError:  # Python 3.9 and 3.10
    tomllib = None


MAX_SCAN = 256
MAX_ENTRIES = 32
NAMES_BYTES = 2 * 1024
README_BYTES = 3 * 1024
README_LINES = 32
MAX_MANIFEST_BYTES = 32 * 1024
READMES = ("README.md", "README.zh-CN.md", "README.rst", "README.txt", "README")
MANIFESTS = ("package.json", "pyproject.toml", "Cargo.toml", "setup.cfg")
TOML_FIELD = re.compile(
    r"""^[ \t]*(name|description)[ \t]*=[ \t]*("(?:[^"\\]|\\.)*"|'[^']*')[ \t]*(?:\#.*)?$"""
)


def empty_context():
    return {"path": ".", "entries": [], "entries_truncated": False,
            "readme": None, "manifest": None, "warnings": []}


def _json_size(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def _clip(text, budget):
    """Bound the UTF-8 and JSON-escaped forms without splitting a character."""
    encoded = text.encode("utf-8")
    short = encoded[:budget].decode("utf-8", errors="ignore")
    if _json_size(short) - 2 <= budget:
        return short, len(short) < len(text)
    low, high = 0, len(short)
    while low < high:
        mid = (low + high + 1) // 2
        if _json_size(short[:mid]) - 2 <= budget:
            low = mid
        else:
            high = mid - 1
    return short[:low], True


def _excerpt(text):
    source = io.StringIO(text.removeprefix("\ufeff"))
    lines = "".join(source.readline() for _ in range(README_LINES))
    excerpt, clipped = _clip(lines, README_BYTES)
    return excerpt, clipped or bool(source.read(1))


def _simple_toml(text, tables):
    # On older Python, accept single-line quoted fields only. Skip multiline
    # strings entirely so a header in a docstring never becomes project metadata.
    if ('"' * 3) in text or ("'" * 3) in text:
        return {}
    found = {table: {} for table in tables}
    table = None
    for line in text.splitlines():
        header = line.partition("#")[0].strip()
        if header.startswith("["):
            table = header[1:-1] if header.endswith("]") else None
        elif table in found:
            match = TOML_FIELD.fullmatch(line)
            if match:
                key, quoted = match.groups()
                if key in found[table]:
                    return {}
                found[table][key] = json.loads(quoted) if quoted.startswith('"') else quoted[1:-1]
    return next((found[t] for t in tables if found[t]), {})


def _metadata(path, text):
    if len(text.encode("utf-8")) > MAX_MANIFEST_BYTES:
        return None
    text = text.removeprefix("\ufeff")
    if path == "package.json":
        data = json.loads(text)
    elif path == "setup.cfg":
        config = configparser.ConfigParser(interpolation=None, default_section="\x00")
        config.read_string(text)
        data = dict(config["metadata"]) if config.has_section("metadata") else {}
    else:
        tables = ("project", "tool.poetry") if path == "pyproject.toml" else ("package",)
        if tomllib is None:
            data = _simple_toml(text, tables)
        else:
            doc = tomllib.loads(text)
            data = {}
            for table in tables:
                node = doc
                for key in table.split("."):
                    node = node.get(key) if isinstance(node, dict) else None
                if isinstance(node, dict) and any(isinstance(node.get(k), str) for k in ("name", "description")):
                    data = node
                    break
    if not isinstance(data, dict):
        return None
    result = {"path": path, "truncated": False}
    for key, limit in (("name", 160), ("description", 768)):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            result[key], clipped = _clip(value, limit)
            result["truncated"] |= clipped
    return result if "name" in result or "description" in result else None


def collect_context(listing, read_text):
    """read_text uses Engine's regular-file, link, UTF-8 and size checks."""
    result = empty_context()
    names_size = 2
    for entry in listing["entries"]:
        names_size += _json_size(entry) + 2
        if names_size > NAMES_BYTES:
            break
        result["entries"].append(entry)
    result["entries_truncated"] = listing["truncated"] or len(result["entries"]) < len(listing["entries"])

    # The fixed names still work when a directory listing is truncated. Prefer
    # an observed on-disk spelling if it is available.
    file_names = {entry["name"].casefold(): entry["name"] for entry in listing["entries"]
                  if entry["type"] == "file"}
    candidates = []
    for name in READMES:
        candidates.extend((file_names.get(name.casefold(), name), name, name.lower()))
    unreadable = False
    for path in dict.fromkeys(candidates):
        try:
            text, truncated = _excerpt(read_text(path))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            unreadable = True
            continue
        if text.strip():
            result["readme"] = {"path": path, "text": text, "truncated": truncated}
            break

    if result["readme"] is None:
        for path in MANIFESTS:
            try:
                result["manifest"] = _metadata(path, read_text(path))
            except FileNotFoundError:
                continue
            except (OSError, ValueError, RecursionError, configparser.Error):
                unreadable = True
                continue
            if result["manifest"] is not None:
                break
    if unreadable:
        result["warnings"].append("部分说明文件或项目清单无法读取或解析。")
    return result
