"""Single-source HTTP API route shapes, optional fields, and diagnostic operation names."""

CORE_SHAPES = {
    "/api/session": set(),
    "/api/overview": set(),
    "/api/policy": {"mode"},
    "/api/preview": {"text"},
    "/api/allowlist/add": {"entry"},
    "/api/allowlist/remove": {"entry"},
    "/api/trusted/discover": set(),
    "/api/git-auto": {"enabled"},
    "/api/git-policy": {"level"},
    "/api/chat/history": set(),
    "/api/chat/send": {"bridge", "id", "text"},
    "/api/exports/markdown": {"bridge", "id", "path"},
    "/api/exports/source": {"bridge", "id"},
    "/api/execute": {"id"},
    "/api/cancel": {"id"},
    "/api/questions/pending": {"id"},
    "/api/questions/submit": {"id", "answers"},
    "/api/command/stop": {"id"},
    "/api/command/result": {"id"},
    "/api/bridge/start": {"kind"},
    "/api/bridge/resume": {"bridge"},
    "/api/bridge/status": {"bridge"},
    "/api/bridge/pair/begin": set(),
    "/api/bridge/pair/finish": {"id"},
    "/api/bridge/request": {"bridge", "id", "text"},
    "/api/bridge/classify": {"bridge", "text"},
    "/api/bridge/answer": {"bridge", "id", "text"},
    "/api/bridge/activity": {"bridge", "state"},
    "/api/bridge/delivered": {"bridge", "id"},
    "/api/bridge/ack": {"bridge", "id"},
    "/api/bridge/stop": {"bridge"},
}

FEATURE_SHAPES = {
    "/api/workspaces": set(),
    "/api/workspace/switch": {"path"},
    "/api/workspaces/forget": {"path"},
    "/api/sessions/history": {"id"},
    "/api/workspace/complete": {"prefix"},
    "/api/sessions/rename": {"id", "title"},
    "/api/sessions/delete": {"id"},
    # Historical name: this route suggests project file paths for the
# composer's @ references. The v3 codec split should rename it.
"/api/workspace/suggest": {"query"},
    "/api/handoff/preview": set(),
    "/api/handoff/prepare": set(),
    "/api/checkpoints": set(),
    "/api/checkpoints/undo": {"id"},
    "/api/checkpoints/undo_all": set(),
}

API_SHAPES = {**CORE_SHAPES, **FEATURE_SHAPES}

API_OPTIONAL = {
    "/api/preview": {"always_review"},
    "/api/bridge/start": {"question", "refs"},
    "/api/bridge/stop": {"reason"},
    "/api/bridge/pair/begin": {"replace"},
    "/api/allowlist/add": {"cwd", "alias", "source"},
    "/api/allowlist/remove": {"cwd"},
    "/api/execute": {"remember"},
    "/api/bridge/activity": {"id", "text"},
    "/api/chat/history": {"bridge", "after"},
    "/api/chat/send": {"after_message", "refs"},
    "/api/cancel": {"user_feedback"},
    "/api/handoff/preview": {"next_goal", "session_id"},
    "/api/handoff/prepare": {"next_goal", "session_id"},
    "/api/sessions/history": {"before"},
    "/api/bridge/answer": {"command_candidate", "tool_candidate"},
}

OPERATIONS = frozenset(
    {route[len("/api/"):] for route in API_SHAPES}
    | {"diagnostics/export", "diagnostics/event", "events"}
)
