"""Tests for logutil.rotate_log."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import logutil  # noqa: E402


class RotateLogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.path = os.path.join(self.tmp, "sync.log")

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, path: str, text: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def _read(self, path: str) -> str:
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_small_file_is_noop(self):
        self._write(self.path, "tiny")
        self.assertFalse(logutil.rotate_log(self.path, max_bytes=100))
        self.assertTrue(os.path.exists(self.path))
        self.assertFalse(os.path.exists(self.path + ".1"))

    def test_large_file_moves_to_backup_one(self):
        self._write(self.path, "x" * 200)
        self.assertTrue(logutil.rotate_log(self.path, max_bytes=100, backups=3))
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(self._read(self.path + ".1"), "x" * 200)

    def test_backups_shift_and_oldest_is_dropped(self):
        self._write(self.path, "current")
        self._write(self.path + ".1", "one")
        self._write(self.path + ".2", "two")
        self._write(self.path + ".3", "three")
        self.assertTrue(logutil.rotate_log(self.path, max_bytes=5, backups=3))
        self.assertEqual(self._read(self.path + ".1"), "current")
        self.assertEqual(self._read(self.path + ".2"), "one")
        self.assertEqual(self._read(self.path + ".3"), "two")
        self.assertFalse(os.path.exists(self.path + ".4"))

    def test_missing_file_is_noop(self):
        self.assertFalse(logutil.rotate_log(os.path.join(self.tmp, "nope.log")))
        self.assertFalse(os.path.exists(self.path + ".1"))

    def test_zero_backups_is_noop(self):
        self._write(self.path, "x" * 200)
        self.assertFalse(logutil.rotate_log(self.path, max_bytes=10, backups=0))
        self.assertTrue(os.path.exists(self.path))


if __name__ == "__main__":
    unittest.main()
