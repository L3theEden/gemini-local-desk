"""Canonical argument fields shared by the validators and the chat guide."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Fields:
    required: tuple = ()
    optional: tuple = ()

    @property
    def names(self):
        return frozenset(self.required + self.optional)

    def accepts(self, value):
        return isinstance(value, dict) and set(self.required) <= value.keys() <= self.names

    def signature(self, **nested):
        fields = [f"{name}:{nested[name]}" if name in nested else name for name in self.required]
        fields.extend(name + "?" for name in self.optional)
        return "{" + ",".join(fields) + "}"


READ_LINES = Fields(("path",), ("start", "limit"))
READ_BYTES = Fields(("path", "offset_bytes"), ("limit_bytes", "version"))
EDIT_ITEM = Fields(("old_text", "new_text"))
QUESTION = Fields(("id", "question", "options"), ("multiple",))
COMMAND_METADATA = Fields((), ("cwd", "timeout_seconds"))

TOOL_ARGS = {
    "context": Fields(),
    "list": Fields((), ("path", "limit", "offset")),
    "search": Fields((), ("mode", "query", "glob", "path", "case_sensitive", "limit", "offset")),
    "read": Fields(("files",)),  # Single-file forms use READ_LINES or READ_BYTES.
    "edit": Fields(("path", "edits")),
    "write": Fields(("path", "content")),
    "move": Fields(("src", "dst")),
    "remove": Fields(("path",)),
    "command": Fields(("command",), COMMAND_METADATA.optional),
    "mkdir": Fields(("path",)),
    "run": Fields(("task",)),
    "ask_user": Fields(("questions",)),
    "tool_help": Fields((), ("tool",)),
}
