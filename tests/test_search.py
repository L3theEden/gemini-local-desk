import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from localdesk import search
from localdesk.engine import Engine, MAX_FILE


class SearchTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name) / "workspace"
        self.root.mkdir()
        self.engine = Engine(self.root, {})

    def file(self, path, text=""):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode("utf-8"))
        return file

    def search(self, tool, **args):
        _, plan = self.engine.preview({"tool": tool, "args": args})
        return self.engine.execute(plan)

    def test_filename_globs_are_relative_to_the_search_root(self):
        for path in ("main.py", "src/a.py", "src/pkg/b.py", "other/b.py"):
            self.file(path)

        def paths(pattern, path="."):
            return {item["path"] for item in self.search("find", pattern=pattern, path=path)["matches"]}

        self.assertEqual(self.search("find", path="src"), self.search("find", path="src", pattern="*"))
        self.assertEqual(paths("**/*.py"), {"main.py", "src/a.py", "src/pkg/b.py", "other/b.py"})
        self.assertEqual(paths("src/*.py"), {"src/a.py"})
        self.assertEqual(paths("*.py", "src"), {"src/a.py", "src/pkg/b.py"})
        self.assertEqual(paths("./pkg/[ab].py", "src"), {"src/pkg/b.py"})
        self.assertEqual(paths("b.py", "src/pkg/b.py"), {"src/pkg/b.py"})
        self.assertIn({"path": "src/pkg", "type": "dir"}, self.search("find", pattern="pkg")["matches"])

    def test_find_pagination_exhausts_stable_results_without_duplicates(self):
        for path in ("c.py", "B.py", "a.py", "src/a.py"):
            self.file(path)
        first = self.search("find", pattern="*.py", limit=2)
        self.assertEqual([m["path"] for m in first["matches"]], ["a.py", "B.py"])
        self.assertEqual(first["next_offset"], 2)
        second = self.search("find", pattern="*.py", limit=2, offset=first["next_offset"])
        self.assertEqual([m["path"] for m in second["matches"]], ["c.py", "src/a.py"])
        self.assertIsNone(second["next_offset"])
        self.assertFalse(second["scan_truncated"])
        self.assertEqual(self.search("find", pattern="*.py", offset=99)["matches"], [])

    def test_grep_is_literal_one_hit_per_line_and_returns_real_source_columns(self):
        self.file("src/notes.txt", "Straße " * 25 + "NUDEL NUDEL\r\nregex.*literal\n" + "x" * 600 + "NUDEL")
        self.file("src/other.md", "NUDEL")
        result = self.search("grep", query="nudel", glob="**/*.txt", path="src", case_sensitive=False)
        self.assertEqual([(m["path"], m["line"]) for m in result["matches"]],
                         [("src/notes.txt", 1), ("src/notes.txt", 3)])
        for match, column in zip(result["matches"], [len("Straße " * 25) + 1, 601]):
            self.assertEqual(match["column"], column)
            local_offset = column - match["excerpt_column"]
            self.assertEqual(match["text"][local_offset:local_offset + 5], "NUDEL")
            self.assertTrue(match["line_truncated"])
            self.assertLessEqual(len(match["text"].encode("utf-8")), search.MAX_EXCERPT_BYTES)
        self.assertFalse(self.search("grep", query="nudel")["matches"])
        literal = self.search("grep", query=".*", path="src/notes.txt")["matches"]
        self.assertEqual(len(literal), 1)
        self.assertEqual(literal[0]["line"], 2)
        folded = self.search("grep", query="STRASSE", path="src/notes.txt", case_sensitive=False)
        self.assertEqual(folded["matches"][0]["column"], 1)

    def test_grep_pages_resume_at_matches_on_same_file(self):
        self.file("notes", ("to find\n" * 3) + "rest")
        first = self.search("grep", query="find", limit=1)
        self.assertEqual(first["matches"][0]["line"], 1)
        result = self.search("grep", query="find", offset=first["next_offset"], limit=2)
        self.assertEqual([m["line"] for m in result["matches"]], [2, 3])
        self.assertIsNone(result["next_offset"])

    def test_private_link_special_and_oversize_files_stay_out(self):
        self.file(".env", "secret")
        self.file("nested/secrets.toml", "secret")
        self.file(".git/history", "secret")
        (self.root / "large.txt").write_bytes(b"secret" + b"x" * MAX_FILE)
        outside = self.root.parent / "outside.txt"
        outside.write_text("secret")
        os.link(outside, self.root / "hardlink")
        if os.name == "posix":
            (self.root / "link").symlink_to(outside)
            (self.root / "linked-dir").symlink_to(self.root.parent, target_is_directory=True)
            os.mkfifo(self.root / "pipe")
        (self.root / "binary").write_bytes(b"secret\0")
        listing = self.search("find", pattern="*")
        self.assertEqual({m["path"] for m in listing["matches"]}, {"nested", "binary", "large.txt"})
        huge = self.search("find", pattern="*.txt", path="large.txt")
        self.assertEqual(huge["matches"], [{"path": "large.txt", "type": "file"}])
        result = self.search("grep", query="secret")
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["skipped"], 2)
        self.assertEqual(self.search("grep", query="secret", path="large.txt")["skipped"], 1)
        for path in (".env", "../outside.txt", "hardlink"):
            with self.subTest(path=path), self.assertRaises((OSError, ValueError)):
                self.search("grep", query="secret", path=path)

    def test_generated_directories_preserve_budget_for_source_and_allow_explicit_scope(self):
        self.file("src/main.py", "needle")
        for i in range(8):
            self.file(f"node_modules/file{i}.js", "needle")
        self.file("src/__pycache__/cached", "needle")
        with patch.object(search, "MAX_FILES", 1):
            result = self.search("grep", query="needle")
        self.assertEqual([m["path"] for m in result["matches"]], ["src/main.py"])
        self.assertFalse(result["scan_truncated"])
        self.assertEqual(result["ignored_directories"], 2)
        result = self.search("find", pattern="*.js")
        self.assertEqual(result["matches"], [])
        self.assertEqual(len(self.search("find", pattern="*.js", path="node_modules")["matches"]), 8)
        self.assertEqual(len(self.search("grep", query="needle", path="src/__pycache__")["matches"]), 1)

    def test_scan_bound_and_result_page_have_distinct_markers(self):
        for name in ("a", "b", "c", "d"):
            self.file(name, "12345")
        with patch.object(search, "MAX_PER_DIRECTORY", 2):
            result = self.search("find", pattern="*")
            self.assertEqual(len(result["matches"]), 2)
            self.assertEqual(result["scanned_entries"], 2)
            self.assertIsNone(result["next_offset"])
            self.assertTrue(result["scan_truncated"])
            self.assertIn("directory_entries", result["scan_limits"])
        with patch.object(search, "MAX_BYTES", 5):
            result = self.search("grep", query="1")
            self.assertEqual(len(result["matches"]), 1)
            self.assertIn("read_bytes", result["scan_limits"])
            self.assertIsNone(result["next_offset"])
        with patch.object(search, "MAX_FILES", 1):
            result = self.search("grep", query="1", limit=1)
            self.assertIn("files", result["scan_limits"])
            self.assertIsNone(result["next_offset"])

    def test_growth_after_listing_does_not_exceed_the_charged_file_size(self):
        target = self.file("notes.txt", "old")
        original_list = self.engine._list
        def list_then_grow(*args, **kwargs):
            listing = original_list(*args, **kwargs)
            target.write_bytes(b"new content after listing")
            return listing
        with patch.object(self.engine, "_list", side_effect=list_then_grow):
            result = self.search("grep", query="new")
        self.assertEqual(result["matches"], [])
        self.assertEqual(result["skipped"], 1)

    def test_search_preview_and_argument_validation(self):
        with patch.object(self.engine, "_directory", side_effect=AssertionError):
            preview, _ = self.engine.preview({"tool": "grep", "args": {"query": "一行", "glob": "*.txt"}})
            self.assertEqual(json.loads(preview["detail"])["query"], "一行")
        cases = [("grep", {"query": ""}), ("grep", {"query": "a\nb"}), ("grep", {"query": "x" * 257}),
                 ("grep", {"query": "x", "case_sensitive": 1}), ("grep", {"query": "x", "offset": -1}),
                 ("find", {"pattern": "../../outside"}), ("find", {"pattern": "/tmp/*"}), ("find", {"pattern": ""}),
                 ("find", {"pattern": "*", "limit": False}), ("find", {"pattern": "*", "extra": 0})]
        for tool, args in cases:
            with self.subTest(tool=tool, args=args), self.assertRaises(ValueError):
                self.engine.preview({"tool": tool, "args": args})

    def test_limited_reply_size_has_usable_next_offset(self):
        descriptive = "x" * 125
        for i in range(55):
            self.file(f"{descriptive}{i}", " " * 20 + "q" * 150 + "\n")
        with patch.object(search, "MAX_RESULT_BYTES", 1750):
            first = self.search("grep", query="q", limit=100)
            second = self.search("grep", query="q", offset=first["next_offset"], limit=100)
            self.assertGreater(len(first["matches"]), 0)
            self.assertEqual(first["next_offset"], len(first["matches"]))
            self.assertLess(len(json.dumps(first["matches"]).encode()), 1750)
            self.assertNotEqual(first["matches"][0]["path"], second["matches"][0]["path"])
            self.assertFalse(first["scan_truncated"])


if __name__ == "__main__":
    unittest.main()
