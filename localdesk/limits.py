"""Single source for every user-facing quota and budget in the desk.

Each module keeps importing these names from its own namespace for backwards
compatibility, but the values live here so the reference table in
docs/reference.md has exactly one code counterpart to stay in sync with.
The consistency test in tests/test_limits.py pins the current contract.
"""

# Sessions and workspaces (localdesk/workspaces.py)
MAX_SESSION_BYTES = 2 * 1024 * 1024      # Per-session journal on disk
MAX_SESSIONS = 20                        # Active sessions per project
MAX_RECENT = 10                          # Remembered recent projects
MAX_TOOL_PREVIEW = 4 * 1024              # Stored tool-result preview per row

# @ references attached to a message (localdesk/attachments.py)
MAX_REFERENCES = 5
MAX_FILE_BYTES = 16 * 1024               # Per referenced file
MAX_TOTAL_BYTES = 32 * 1024              # All references on one message

# Handoff summaries (localdesk/handoff.py)
MAX_HANDOFF_BYTES = 12 * 1024
MAX_HANDOFF_PATHS = 32
MAX_HANDOFF_FILES = 64

# Undo snapshots (localdesk/checkpoints.py)
MAX_CHECKPOINT_BYTES = 32 * 1024 * 1024
MAX_CHECKPOINTS = 1024

# Trusted commands (localdesk/allowlist.py)
MAX_ALLOWLIST_ENTRIES = 64
MAX_ALLOWLIST_BYTES = 64 * 1024
MAX_ALIAS_LENGTH = 40

# Live chat transcript (localdesk/chat.py)
MAX_HISTORY = 512 * 1024
MAX_MESSAGES = 120
MAX_IDS = 2048
MAX_ANSWER = 256 * 1024
MAX_DISPLAY = 96 * 1024
MAX_DRAFT = 12 * 1024
MAX_TOOL_RESULT = 16 * 1024

# Turn transport (localdesk/server.py)
MAX_AUTO_COMMAND_SECONDS = 30            # Auto-approved command ceiling
MAX_BATCH_REPLY_BYTES = 32 * 1024        # One batch reply message envelope
