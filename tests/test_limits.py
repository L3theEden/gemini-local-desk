"""The limits table is a contract: changing a value must be a deliberate act."""

import unittest

from localdesk import limits


class LimitsContractTests(unittest.TestCase):
    def test_documented_values_are_pinned(self):
        expected = {
            "MAX_SESSION_BYTES": 2 * 1024 * 1024, "MAX_SESSIONS": 20, "MAX_RECENT": 10,
            "MAX_TOOL_PREVIEW": 4 * 1024,
            "MAX_REFERENCES": 5, "MAX_FILE_BYTES": 16 * 1024, "MAX_TOTAL_BYTES": 32 * 1024,
            "MAX_HANDOFF_BYTES": 12 * 1024, "MAX_HANDOFF_PATHS": 32, "MAX_HANDOFF_FILES": 64,
            "MAX_CHECKPOINT_BYTES": 32 * 1024 * 1024, "MAX_CHECKPOINTS": 1024,
            "MAX_ALLOWLIST_ENTRIES": 64, "MAX_ALLOWLIST_BYTES": 64 * 1024, "MAX_ALIAS_LENGTH": 40,
            "MAX_HISTORY": 512 * 1024, "MAX_MESSAGES": 120, "MAX_IDS": 2048,
            "MAX_ANSWER": 256 * 1024, "MAX_DISPLAY": 96 * 1024, "MAX_DRAFT": 12 * 1024,
            "MAX_TOOL_RESULT": 16 * 1024,
            "MAX_AUTO_COMMAND_SECONDS": 30, "MAX_BATCH_REPLY_BYTES": 32 * 1024,
        }
        for name, value in expected.items():
            with self.subTest(limit=name):
                self.assertEqual(getattr(limits, name), value,
                                 f"{name} 变更需要同步更新 docs/reference.md 的限额说明。")

    def test_every_consumer_module_shares_one_source(self):
        from localdesk import allowlist, attachments, chat, checkpoints, server, workspaces
        samples = [
            (workspaces.MAX_SESSIONS, limits.MAX_SESSIONS),
            (attachments.MAX_REFERENCES, limits.MAX_REFERENCES),
            (checkpoints.MAX_CHECKPOINTS, limits.MAX_CHECKPOINTS),
            (allowlist.MAX_ALLOWLIST_ENTRIES, limits.MAX_ALLOWLIST_ENTRIES),
            (chat.MAX_MESSAGES, limits.MAX_MESSAGES),
            (server.MAX_BATCH_REPLY_BYTES, limits.MAX_BATCH_REPLY_BYTES),
        ]
        for module_value, shared in samples:
            self.assertIs(module_value, shared)


if __name__ == "__main__":
    unittest.main()
