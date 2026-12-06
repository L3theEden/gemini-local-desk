"""Directory completion uses the host path syntax without switching projects."""

import ntpath
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from localdesk.workbench import WorkbenchFeatures


class WorkspaceCompletionTests(unittest.TestCase):
    def setUp(self):
        self.features = WorkbenchFeatures()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        for name in ("project", "project two", ".hidden"):
            (self.base / name).mkdir()
        (self.base / "plain.txt").write_text("not a directory", encoding="utf-8")

    def complete(self, prefix):
        return self.features._complete_workspace_path(prefix)["completions"]

    def test_native_paths_and_both_windows_separators(self):
        for separator in {os.sep, os.altsep} - {None}:
            with self.subTest(separator=separator):
                prefix = str(self.base) + separator
                self.assertEqual([Path(item).name for item in self.complete(prefix)], ["project", "project two"])
                self.assertEqual([Path(item).name for item in self.complete(prefix + "project t")], ["project two"])
                self.assertTrue(all(item.endswith(os.sep) for item in self.complete(prefix)))
                self.assertEqual([Path(item).name for item in self.complete(prefix + ".")], [".hidden"])

    def test_user_home_expansion(self):
        with patch.dict(os.environ, {"HOME": str(self.base), "USERPROFILE": str(self.base)}):
            self.assertEqual([Path(item).name for item in self.complete("~/pro")], ["project", "project two"])
            self.assertEqual([Path(item).name for item in self.complete("~/")], ["project", "project two"])

    def test_invalid_relative_missing_and_file_paths(self):
        for prefix in (None, 1, [], {}, "", ".", "relative/path", "C:relative", "x" * 4097, "\x00"):
            with self.subTest(prefix=prefix):
                self.assertEqual(self.complete(prefix), [])
        self.assertEqual(self.complete(str(self.base / "missing") + os.sep), [])
        self.assertEqual(self.complete(str(self.base / "plain.txt") + os.sep), [])

    def test_result_limit_is_applied_after_filtering(self):
        for number in range(12):
            (self.base / ("dir%02d" % number)).mkdir()
        self.assertEqual([Path(item).name for item in self.complete(str(self.base) + os.sep + "dir")],
                         ["dir%02d" % number for number in range(8)])

    def test_windows_drive_unc_and_case_matching_on_every_host(self):
        # Use the standard Windows path parser even on Unix. Native Windows
        # CI also runs the real-filesystem tests above with backslash paths.
        cases = [
            ("C:\\Users\\Desk\\pro", "C:\\Users\\Desk"),
            ("C:/Users/Desk/pro", "C:\\Users\\Desk"),
            ("C:\\Users\\Desk\\PRO", "C:\\Users\\Desk"),
            ("C:\\Users\\Desk\\", "C:\\Users\\Desk"),
            ("\\\\server\\share\\pro", "\\\\server\\share\\"),
            ("\\\\server\\share\\", "\\\\server\\share\\"),
        ]
        for prefix, parent in cases:
            scanned = []

            def scandir(target):
                scanned.append(target)
                return [SimpleNamespace(name="Project", path=ntpath.join(target, "Project"), is_dir=lambda: True),
                        SimpleNamespace(name="Profile.txt", path=ntpath.join(target, "Profile.txt"), is_dir=lambda: False)]

            with self.subTest(prefix=prefix), patch("localdesk.workbench.os", SimpleNamespace(path=ntpath, scandir=scandir)):
                self.assertEqual(self.complete(prefix), [ntpath.join(parent, "Project", "")])
                self.assertEqual(scanned, [parent])

    def test_inaccessible_directory_or_entry_is_skipped(self):
        with patch("localdesk.workbench.os.scandir", side_effect=PermissionError):
            self.assertEqual(self.complete(str(self.base) + os.sep), [])
        broken = SimpleNamespace(name="project", path=str(self.base / "project"),
                                 is_dir=lambda: (_ for _ in ()).throw(PermissionError()))
        with patch("localdesk.workbench.os.scandir", return_value=[broken]):
            self.assertEqual(self.complete(str(self.base) + os.sep), [])


if __name__ == "__main__":
    unittest.main()
