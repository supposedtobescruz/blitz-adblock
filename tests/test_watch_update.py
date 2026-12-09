"""Tests for watch_update: updater log classification and log tailing."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import watch_update  # noqa: E402

# Verbatim lines from Blitz 3.0.35 app.log.
NO_UPDATE_LINE = (
    "info [2026-11-6 19:41:52] Update for version 3.0.35 is not available "
    "(latest version: 3.0.35, downgrade is disallowed)."
)
UPDATE_LINE = (
    "info [2026-11-6 19:45:52] Found version 3.0.36 "
    "(url: https://update.blitz.gg/blitz-3.0.36.exe)"
)


class ClassifyTests(unittest.TestCase):
    def test_no_update_line_is_none_verdict(self):
        self.assertEqual(watch_update.classify([NO_UPDATE_LINE]), "none")

    def test_found_version_is_update_verdict(self):
        self.assertEqual(watch_update.classify([UPDATE_LINE]), "update")

    def test_checking_for_update_is_undecided(self):
        self.assertIsNone(
            watch_update.classify(["info [2026-11-6 19:41:51] Checking for update"])
        )

    def test_checking_for_update_failed_is_not_a_definitive_none(self):
        self.assertIsNone(
            watch_update.classify(
                ["info [2026-11-6 19:41:51] Checking for update failed"]
            )
        )

    def test_failed_check_then_found_version_is_update(self):
        failed = "info [2026-11-6 19:41:51] Checking for update failed"
        self.assertEqual(watch_update.classify([failed, UPDATE_LINE]), "update")

    def test_unrelated_lines_are_undecided(self):
        self.assertIsNone(
            watch_update.classify(
                ["info [2026-11-6 19:41:50] Loaded registry entries", ""]
            )
        )

    def test_line_with_both_markers_prefers_update_because_update_found_is_checked_first(self):
        # classify() checks UPDATE_FOUND before NO_UPDATE inside a line. A
        # contradictory line is not produced by Blitz; this pins precedence.
        line = NO_UPDATE_LINE + " " + UPDATE_LINE
        self.assertEqual(watch_update.classify([line]), "update")

    def test_update_beats_none_regardless_of_order_in_one_chunk(self):
        self.assertEqual(watch_update.classify([NO_UPDATE_LINE, UPDATE_LINE]), "update")
        self.assertEqual(watch_update.classify([UPDATE_LINE, NO_UPDATE_LINE]), "update")

    def test_case_insensitive(self):
        self.assertEqual(watch_update.classify([" FOUND VERSION 9.9.9 "]), "update")
        self.assertEqual(watch_update.classify(["update IS NOT AVAILABLE"]), "none")


class ReadSinceTests(unittest.TestCase):
    def _write(self, path: str, text: str, mode: str = "w") -> None:
        with open(path, mode, encoding="utf-8", newline="") as fh:
            fh.write(text)

    def test_reads_appended_lines_and_advances_offset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            self._write(path, "one\ntwo\n")
            lines, offset = watch_update.read_since(path, 0)
            self.assertEqual(lines, ["one", "two"])
            self.assertEqual(offset, os.path.getsize(path))

            self._write(path, "three\n", mode="a")
            lines, offset2 = watch_update.read_since(path, offset)
            self.assertEqual(lines, ["three"])
            self.assertEqual(offset2, os.path.getsize(path))
            self.assertGreater(offset2, offset)

    def test_returns_nothing_when_no_new_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            self._write(path, "one\n")
            lines, offset = watch_update.read_since(path, 0)
            self.assertEqual(watch_update.read_since(path, offset), ([], offset))
            self.assertEqual(lines, ["one"])

    def test_rotated_log_restarts_from_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            self._write(path, "fresh\n")
            # An offset past EOF means the log was truncated/rotated.
            lines, offset = watch_update.read_since(path, 9999)
            self.assertEqual(lines, ["fresh"])
            self.assertEqual(offset, os.path.getsize(path))

    def test_missing_log_returns_offset_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "missing.log")
            self.assertEqual(watch_update.read_since(path, 42), ([], 42))

    def test_unterminated_final_line_is_held_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            self._write(path, "abcdef")
            self.assertEqual(watch_update.read_since(path, 3), ([], 3))

            self._write(path, "\n", mode="a")
            lines, offset = watch_update.read_since(path, 3)
            self.assertEqual(lines, ["def"])
            self.assertEqual(offset, 7)

    def test_complete_lines_advance_past_partial_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            self._write(path, "one\ntwo")
            lines, offset = watch_update.read_since(path, 0)
            self.assertEqual(lines, ["one"])
            self.assertEqual(offset, 4)

            self._write(path, "\nthree\n", mode="a")
            lines, offset = watch_update.read_since(path, offset)
            self.assertEqual(lines, ["two", "three"])
            self.assertEqual(offset, os.path.getsize(path))

    def test_verdict_split_across_reads_matches_on_second_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            half = len(UPDATE_LINE) // 2
            self._write(path, UPDATE_LINE[:half])
            lines, offset = watch_update.read_since(path, 0)
            self.assertEqual(lines, [])
            self.assertEqual(offset, 0)

            self._write(path, UPDATE_LINE[half:] + "\n", mode="a")
            lines, offset = watch_update.read_since(path, offset)
            self.assertEqual(watch_update.classify(lines), "update")
            self.assertEqual(offset, os.path.getsize(path))


class DefaultPathTests(unittest.TestCase):
    def test_missing_env_is_absolute_and_not_found(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("LOCALAPPDATA", None)
            os.environ.pop("APPDATA", None)
            asar = watch_update.default_asar_path()
            exe = watch_update.default_exe_path()
            app_log = watch_update.default_app_log_path()
        for path in (asar, exe, app_log):
            self.assertTrue(os.path.isabs(path))
            self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
