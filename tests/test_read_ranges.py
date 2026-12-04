import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

from localdesk import engine


class ReadRangeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.file = self.root / "report.txt"
        self.engine = engine.Engine(self.root, {})

    def preview(self, **args):
        return self.engine.preview({"tool": "read", "args": {"path": "report.txt", **args}})

    def read(self, **args):
        return self.engine.execute(self.preview(**args)[1])

    def test_range_pages_reassemble_large_utf8_file_without_splitting_characters(self):
        source = "abc茶🌊\r\n" * 17000 + "末尾"
        self.file.write_bytes(source.encode())
        offset, parts, continuation = 0, [], {}
        while True:
            result = self.read(offset_bytes=offset, **continuation)
            if continuation:
                self.assertEqual(result["version"], continuation["version"])
            continuation = {"version": result["version"]}
            chunk = result["text"]
            self.assertEqual(result["offset_bytes"], offset)
            self.assertEqual(result["total_bytes"], self.file.stat().st_size)
            self.assertEqual(result["bytes_read"], len(chunk.encode()))
            self.assertGreater(result["bytes_read"], 0)
            self.assertLessEqual(result["bytes_read"], engine.MAX_READ)
            parts.append(chunk)
            offset += result["bytes_read"]
            if result["eof"]:
                self.assertIsNone(result["next_offset_bytes"])
                break
            self.assertEqual(result["next_offset_bytes"], offset)
        self.assertEqual("".join(parts), source)

    def test_eof_short_pages_and_offsets_inside_multibyte_characters(self):
        self.file.write_bytes(b"")
        empty = self.read(offset_bytes=0)
        self.assertEqual((empty["text"], empty["bytes_read"], empty["next_offset_bytes"], empty["eof"]),
                         ("", 0, None, True))
        self.file.write_bytes("a茶🌊".encode())
        self.assertEqual(self.read(offset_bytes=0, limit_bytes=1)["text"], "a")
        self.assertEqual(self.read(offset_bytes=0, limit_bytes=3)["next_offset_bytes"], 1)
        self.assertEqual(self.read(offset_bytes=1, limit_bytes=3)["text"], "茶")
        self.assertEqual(self.read(offset_bytes=4, limit_bytes=4)["text"], "🌊")
        self.assertTrue(self.read(offset_bytes=8)["eof"])
        for offset in [2, 3, 5, 6, 7]:
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, "offset_bytes"):
                self.read(offset_bytes=offset)
        with self.assertRaisesRegex(ValueError, "4 字节"):
            self.read(offset_bytes=4, limit_bytes=1)

    def test_long_line_handoff_preserves_legacy_fields_and_every_byte_after_prefix(self):
        first = "标题\r\n"
        long_line = "a" + "茶🌊" * 7000 + "\r\n"
        last = "最后一行"
        self.file.write_bytes((first + long_line + last).encode())
        page = self.read(start=2)
        self.assertTrue(page["line_truncated"] and page["byte_limit_reached"])
        self.assertEqual(page["next_start"], 3)
        self.assertEqual(self.read(start=3)["text"], last)
        cursor = len(first.encode()) + len(page["text"].encode())
        self.assertEqual(page["next_offset_bytes"], cursor)
        following = self.read(offset_bytes=cursor, version=page["version"])
        self.assertEqual(following["version"], page["version"])
        self.assertEqual(page["text"] + following["text"], long_line + last)
        self.file.write_bytes(long_line.encode())
        only = self.read()
        self.assertTrue(only["line_truncated"])
        self.assertFalse(only["more_lines"])
        self.assertIsNone(only["next_start"])
        self.assertEqual(only["text"] + self.read(offset_bytes=only["next_offset_bytes"])["text"], long_line)

    def test_large_files_use_bounded_seeks_and_keep_other_limits(self):
        with self.file.open("wb") as stream:
            stream.seek(engine.MAX_RANGE_FILE - 4)
            stream.write(b"done")
        with self.assertRaisesRegex(ValueError, "二进制"):
            self.read()
        for tool, args in [("write", {"content": "new"}), ("edit", {"edits": [{"old_text": "done", "new_text": "ok"}]})]:
            with self.subTest(tool=tool), self.assertRaises(ValueError):
                self.engine.preview({"tool": tool, "args": {"path": "report.txt", **args}})
        actual_fdopen = os.fdopen
        reads = []

        @contextmanager
        def observed_fdopen(*args, **kwargs):
            with actual_fdopen(*args, **kwargs) as stream:
                proxy = Mock(wraps=stream)
                yield proxy
                reads.extend(proxy.read.call_args_list)
                proxy.seek.assert_called_once_with(engine.MAX_RANGE_FILE - 4)

        with patch.object(os, "fdopen", observed_fdopen):
            result = self.read(offset_bytes=engine.MAX_RANGE_FILE - 4, limit_bytes=1)
        self.assertEqual(result["text"], "d")
        self.assertEqual([call.args for call in reads], [(4,)])
        with self.file.open("ab") as stream:
            stream.write(b"!")
        with self.assertRaisesRegex(ValueError, "8 MiB"):
            self.preview(offset_bytes=0)
        with self.assertRaisesRegex(ValueError, "8 MiB"):
            self.preview(start=1)

    def test_line_and_byte_reads_can_share_a_batch_with_missing_files(self):
        heading = "第一行\n第二行\n第三行\n"
        content = heading + "更多内容\n" * 35000
        self.file.write_bytes(content.encode())
        self.assertGreater(self.file.stat().st_size, engine.MAX_FILE)
        single = self.read(start=2, limit=1)
        self.assertEqual((single["text"], single["total_lines"], single["next_start"]), ("第二行\n", 35003, 3))
        with self.assertRaisesRegex(ValueError, "max_lines.*按行使用 path、start、limit"):
            self.preview(max_lines=2)
        with self.assertRaisesRegex(ValueError, "max_lines.*按行使用 path、start、limit"):
            self.engine.preview({"tool": "read", "args": {"files": [{"path": "report.txt", "max_lines": 2}]}})
        with self.assertRaisesRegex(ValueError, "unknown_key"):
            self.preview(unknown_key=1)

        _, pending = self.engine.preview({"tool": "read", "args": {"files": [
            {"path": "report.txt", "offset_bytes": 0, "limit_bytes": 32},
            {"path": "missing.txt", "offset_bytes": 0},
            {"path": "report.txt", "start": 3, "limit": 1},
            {"path": "report.txt", "offset_bytes": 0, "limit_bytes": engine.MAX_READ},
        ]}})
        result = self.engine.execute(pending)
        self.assertEqual(result["read_count"], 3)
        first, bad, third, last = result["files"]
        self.assertLessEqual(first["bytes_read"], 32)
        self.assertEqual((bad["path"], third["text"]), ("missing.txt", "第三行\n"))
        self.assertIn("不存在", bad["error"])
        self.assertLessEqual(last["bytes_read"], engine.MAX_READ // 4)
        self.assertEqual(last["next_offset_bytes"], last["bytes_read"])

    def test_binary_invalid_utf8_and_partial_invalid_trailing_character(self):
        for raw, size in [(b"a\x00", 2), (b"\xff", 1), (b"a\xe4\xff", 2),
                          (b"a\xe4\xb8", 3), (b"\xed\xa0\x80", 3)]:
            self.file.write_bytes(raw)
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.read(offset_bytes=0, limit_bytes=size)
        self.file.write_bytes(b"text\x00")
        self.assertEqual(self.read(offset_bytes=0, limit_bytes=4)["text"], "text")

    def test_arguments_and_stale_file_approval(self):
        self.file.write_bytes(b"old")
        for args in [{"offset_bytes": -1}, {"offset_bytes": 4}, {"offset_bytes": False},
                     {"offset_bytes": 0, "limit_bytes": 0}, {"offset_bytes": 0, "limit_bytes": True},
                     {"offset_bytes": 0, "limit_bytes": engine.MAX_READ + 1}, {"limit_bytes": 1},
                     {"offset_bytes": 0, "start": 1}, {"offset_bytes": 0, "limit": 1},
                     {"version": "0" * 64}, {"offset_bytes": 0, "version": 3},
                     {"offset_bytes": 0, "version": ""}]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.preview(**args)
        _, before = self.preview(offset_bytes=0)
        replacement = self.root / "other"
        replacement.write_bytes(b"new")
        os.replace(replacement, self.file)
        with self.assertRaisesRegex(ValueError, "变化"):
            self.engine.execute(before)

    def test_version_detects_between_page_edits_and_old_requests_remain_valid(self):
        self.file.write_bytes(b"oldtail")
        first = self.read(offset_bytes=0, limit_bytes=3)
        self.assertRegex(first["version"], r"^[0-9a-f]{64}$")
        args = {"offset_bytes": first["next_offset_bytes"], "version": first["version"]}
        self.assertEqual(self.read(**args)["text"], "tail")
        self.file.write_bytes(b"updated")
        st = self.file.stat()
        os.utime(self.file, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
        with self.assertRaisesRegex(ValueError, "重新读取"):
            self.preview(**args)
        fresh = self.read(offset_bytes=0)
        self.assertEqual(fresh["text"], "updated")
        self.assertNotEqual(fresh["version"], first["version"])

    def test_file_protections_apply_to_byte_reads(self):
        self.file.write_bytes(b"safe")
        paths = ["../escape", ".env", "secrets.json", "private.key"]
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.root / "pipe")
            (self.root / "link").symlink_to(self.file)
            paths.extend(["pipe", "link"])
        os.link(self.file, self.root / "alias")
        paths += ["alias", "report.txt"]
        for path in paths:
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.preview(path=path, offset_bytes=0)


if __name__ == "__main__":
    unittest.main()
