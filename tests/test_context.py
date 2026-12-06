import json
import os
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from localdesk import context
from localdesk.engine import Engine, MAX_FILE


class ContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "project"
        self.root.mkdir()
        self.engine = Engine(self.root, {})
        self.request = {"tool": "context", "args": {}}

    def collect(self):
        _, plan = self.engine.preview(self.request)
        return self.engine.execute(plan)

    def test_preview_does_not_scan_or_read_and_has_no_configurable_paths(self):
        with patch.object(self.engine, "_directory", side_effect=AssertionError):
            preview, _ = self.engine.preview(self.request)
        self.assertIn("README", preview["detail"])
        self.assertIn("名称和描述", preview["detail"])
        with self.assertRaises(ValueError):
            self.engine.preview({"tool": "context", "args": {"path": "nested"}})

    def test_single_root_level_and_one_attributed_readme(self):
        (self.root / "src").mkdir()
        (self.root / "src" / "private-source.py").write_text("PRIVATE_SOURCE")
        (self.root / ".env").write_text("ENV_VALUE")
        (self.root / "credentials.json").write_text("PRIVATE_CREDENTIAL")
        (self.root / "README.md").write_bytes(b"# Tea timer\n\nLocal kitchen timer.\n")
        (self.root / "README.txt").write_text("SECOND_README")
        (self.root / "package.json").write_text('{"description":"MANIFEST_DESCRIPTION"}')
        result = self.collect()
        self.assertEqual(result["readme"], {"path": "README.md", "text": "# Tea timer\n\nLocal kitchen timer.\n",
                                            "truncated": False})
        self.assertIsNone(result["manifest"])
        self.assertFalse(result["entries_truncated"])
        self.assertEqual(result["warnings"], [])
        self.assertIn({"name": "src", "type": "dir"}, result["entries"])
        for hidden in (".env", "credentials", "PRIVATE_", "MANIFEST_DESCRIPTION", "SECOND_README",
                       str(self.root), "private-source"):
            self.assertNotIn(hidden, json.dumps(result))

    def test_large_directory_multibyte_excerpt_and_json_budgets(self):
        for i in range(70):
            (self.root / ("x" * 120 + str(i))).touch()
        text = "温度计\n" + ('"' * 8000) + "尾部\n"
        (self.root / "README.md").write_bytes(text.encode("utf-8"))
        result = self.collect()
        self.assertTrue(result["entries_truncated"])
        self.assertTrue(result["readme"]["truncated"])
        self.assertTrue(text.startswith(result["readme"]["text"]))
        self.assertNotIn("尾部", result["readme"]["text"])
        self.assertLessEqual(len(result["entries"]), context.MAX_ENTRIES)
        self.assertLess(len(json.dumps(result, ensure_ascii=False).encode()), 6 * 1024)
        (self.root / "README.md").write_bytes(("一\n" * 33).encode("utf-8"))
        result = self.collect()
        self.assertEqual(result["readme"]["text"], "一\n" * 32)
        self.assertTrue(result["readme"]["truncated"])

    def test_project_guide_priority_budget_and_link_protection(self):
        (self.root / "CONTRIBUTING.md").write_text("Fallback instructions", encoding="utf-8")
        guide = self.root / "AGENTS.md"
        guide.write_text("规范" * 5000, encoding="utf-8")
        result = self.collect()["agent_guide"]
        self.assertEqual(result["path"], "AGENTS.md")
        self.assertLessEqual(len(result["text"].encode("utf-8")), 3072)
        self.assertTrue(result["truncated"])
        guide.unlink()
        (self.root / "CLAUDE.md").write_text("Claude rules", encoding="utf-8")
        self.assertEqual(self.collect()["agent_guide"]["path"], "CLAUDE.md")
        (self.root / "CLAUDE.md").unlink()
        (self.root / "GEMINI.md").write_text("Gemini rules", encoding="utf-8")
        self.assertEqual(self.collect()["agent_guide"]["path"], "GEMINI.md")
        (self.root / "GEMINI.md").unlink()
        if os.name == "posix":
            guide.symlink_to(self.root / "CONTRIBUTING.md")
        self.assertEqual(self.collect()["agent_guide"]["path"], "CONTRIBUTING.md")

    def test_large_hidden_directory_scan_stops_at_lookahead(self):
        def names():
            for _ in range(context.MAX_SCAN + 1):
                yield SimpleNamespace(name=".hidden")
            raise AssertionError("unbounded scan")
        with patch("localdesk.engine.os.scandir", return_value=nullcontext(names())):
            result = self.collect()
        self.assertEqual(result["entries"], [])
        self.assertTrue(result["entries_truncated"])

    def test_large_readme_falls_back_to_selected_manifest_fields(self):
        (self.root / "README.md").write_bytes(b"x" * (MAX_FILE + 1))
        (self.root / "package.json").write_text(json.dumps({
            "name": "timer", "description": "计时" * 500,
            "scripts": {"dev": "private command"}, "author": "Private Person",
            "url": "internal service",
        }))
        result = self.collect()
        self.assertIsNone(result["readme"])
        manifest = result["manifest"]
        self.assertEqual(set(manifest), {"path", "name", "description", "truncated"})
        self.assertEqual(manifest["path"], "package.json")
        self.assertEqual(manifest["name"], "timer")
        self.assertTrue(manifest["truncated"])
        self.assertLessEqual(len(manifest["description"].encode()), 768)
        for private in ("private command", "Private Person", "internal service"):
            self.assertNotIn(private, json.dumps(result))

    def test_python_rust_and_legacy_metadata(self):
        for path, table in (("pyproject.toml", "project"), ("pyproject.toml", "tool.poetry"),
                            ("Cargo.toml", "package")):
            with self.subTest(path=path, table=table):
                file = self.root / path
                file.write_text(f"[{table}]\nname = 'tea'\ndescription = \"Clock #1\" # visible\n"
                                "[private]\ndescription = 'PRIVATE'\n")
                for parser in (None, context.tomllib):
                    with patch.object(context, "tomllib", parser):
                        meta = self.collect()["manifest"]
                        self.assertEqual(meta, {"name": "tea", "description": "Clock #1",
                                                "truncated": False, "path": path})
                file.unlink()
        (self.root / "setup.cfg").write_text("[DEFAULT]\nname=PRIVATE\n[metadata]\ndescription=A timer\n")
        self.assertEqual(self.collect()["manifest"], {"description": "A timer", "path": "setup.cfg",
                                                      "truncated": False})

    def test_unsafe_or_complex_descriptions_do_not_break_context(self):
        (self.root / "README.md").write_bytes(b"\xff")
        (self.root / "package.json").write_text('{"name": "bad"')
        (self.root / "pyproject.toml").write_text('[tool.notes]\ntext = """\n[project]\nname = "PRIVATE"\n"""\n')
        with patch.object(context, "tomllib", None):
            result = self.collect()
        self.assertIsNone(result["readme"])
        self.assertIsNone(result["manifest"])
        self.assertTrue(result["warnings"])
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_linked_readme_is_not_opened(self):
        original = self.root.parent / "outside"
        original.write_text("OUTSIDE_SECRET")
        os.link(original, self.root / "README.md")
        if os.name == "posix":
            (self.root / "README.txt").symlink_to(original)
            os.mkfifo(self.root / "README")
        self.assertIsNone(self.collect()["readme"])
        self.assertNotIn("OUTSIDE_SECRET", json.dumps(self.collect()))

    def test_directory_or_file_failure_returns_partial_evidence_without_local_paths(self):
        (self.root / "README.md").write_text("Visible title")
        with patch.object(self.engine, "_list", side_effect=PermissionError(str(self.root))):
            partial = self.collect()
        self.assertTrue(partial["entries_truncated"])
        self.assertTrue(partial["warnings"])
        self.assertEqual(partial["readme"]["text"], "Visible title")
        (self.root / "README.md").unlink()
        self.root.rmdir()
        missing = self.collect()
        self.assertEqual(missing["entries"], [])
        self.assertTrue(missing["warnings"])
        self.assertNotIn(str(self.root), json.dumps(missing))


if __name__ == "__main__":
    unittest.main()
