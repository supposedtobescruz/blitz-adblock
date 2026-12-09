"""Tests for the stale cookie-snapshot sweep in discover_domains.

The sweep takes an explicit ``base_dir`` so it can run against a temp fixture
root instead of the real system temp directory.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import discover_domains  # noqa: E402

OLD = 25 * 60 * 60  # older than the 24 h cutoff


def make_dir(base: str, name: str, age_seconds: float = 0.0) -> str:
    path = os.path.join(base, name)
    os.makedirs(path)
    if age_seconds:
        stamp = time.time() - age_seconds
        os.utime(path, (stamp, stamp))
    return path


class SweepStaleTempDirsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.now = time.time()

    def tearDown(self):
        self._tmp.cleanup()

    def test_removes_only_stale_matching_dirs(self):
        old = make_dir(self.tmp, "blitz-cookies-old", OLD)
        fresh = make_dir(self.tmp, "blitz-cookies-fresh")
        other = make_dir(self.tmp, "other-dir", OLD)
        prefixed_file = os.path.join(self.tmp, "blitz-cookies-file")
        with open(prefixed_file, "w", encoding="utf-8") as fh:
            fh.write("x")
        if os.name == "nt":
            os.utime(prefixed_file, (self.now - OLD, self.now - OLD))

        removed = discover_domains.sweep_stale_temp_dirs(
            base_dir=self.tmp, now=self.now
        )

        self.assertEqual(removed, 1)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.isdir(fresh))
        self.assertTrue(os.path.isdir(other))
        self.assertTrue(os.path.isfile(prefixed_file))

    def test_missing_base_dir_is_ignored(self):
        missing = os.path.join(self.tmp, "nope")
        self.assertEqual(
            discover_domains.sweep_stale_temp_dirs(base_dir=missing, now=self.now),
            0,
        )

    def test_scan_is_bounded_by_limit(self):
        for i in range(3):
            make_dir(self.tmp, "blitz-cookies-%d" % i, OLD)

        removed = discover_domains.sweep_stale_temp_dirs(
            base_dir=self.tmp, now=self.now, limit=2
        )

        self.assertEqual(removed, 2)
        self.assertEqual(
            len([n for n in os.listdir(self.tmp) if n.startswith("blitz-cookies-")]),
            1,
        )

    def test_default_prefix_matches_tempdir_prefix(self):
        self.assertEqual(discover_domains.TEMP_PREFIX, "blitz-cookies-")


if __name__ == "__main__":
    unittest.main()
