"""Hermetic tests for clear_cache.ps1 using a temporary Blitz directory.

No real Blitz install or %APPDATA%\\Blitz is touched. The script accepts
-BlitDir/-BackupDir/-Marker, so every path here lives under tempfile.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "clear_cache.ps1")
POWERSHELL = shutil.which("powershell")


@unittest.skipUnless(POWERSHELL, "powershell not found")
class ClearCacheTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.blitz = os.path.join(self.tmp, "Blitz")
        self.backup = os.path.join(self.tmp, "BlitzNoAds")
        self.marker = os.path.join(self.tmp, "build", ".cache-clear")
        for name in ("Cache", "Code Cache", "Service Worker"):
            folder = os.path.join(self.blitz, name)
            os.makedirs(folder)
            with open(os.path.join(folder, "sentinel.txt"), "w", encoding="utf-8") as fh:
                fh.write(name)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            [
                POWERSHELL,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                SCRIPT,
                "-BlitzDir",
                self.blitz,
                "-BackupDir",
                self.backup,
                "-Marker",
                self.marker,
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_no_marker_leaves_caches_untouched(self):
        result = self._run()
        self.assertEqual(result.returncode, 0)
        self.assertIn("cache clear not requested", result.stdout)
        for name in ("Cache", "Code Cache", "Service Worker"):
            self.assertTrue(os.path.isdir(os.path.join(self.blitz, name)))
        self.assertFalse(os.path.exists(self.backup))

    def test_marker_moves_caches_to_backup_and_deletes_marker(self):
        os.makedirs(os.path.dirname(self.marker))
        with open(self.marker, "w", encoding="utf-8") as fh:
            fh.write("version 1.2.3 -> 1.2.4")
        result = self._run()
        self.assertEqual(result.returncode, 0)
        for name in ("Cache", "Code Cache", "Service Worker"):
            self.assertFalse(os.path.exists(os.path.join(self.blitz, name)))
        backups = os.listdir(self.backup)
        self.assertEqual(len(backups), 1)
        moved = os.path.join(self.backup, backups[0])
        for name in ("Cache", "Code_Cache", "Service_Worker"):
            self.assertTrue(os.path.isdir(os.path.join(moved, name)), name)
        self.assertFalse(os.path.exists(self.marker))


if __name__ == "__main__":
    unittest.main()
