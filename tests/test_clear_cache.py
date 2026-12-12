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


def _lock_directory(path: str):
    """Open a directory handle without FILE_SHARE_DELETE so a rename fails.

    Returns (kernel32, handle); the caller must call CloseHandle. Test-only:
    this deterministically blocks Move-Item for one cache folder on Windows.
    """
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel32.CreateFileW
    create.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    # GENERIC_READ, FILE_SHARE_READ|FILE_SHARE_WRITE, OPEN_EXISTING,
    # FILE_FLAG_BACKUP_SEMANTICS (required to open a directory).
    handle = create(path, 0x80000000, 0x00000003, None, 3, 0x02000000, None)
    if not handle:
        raise OSError(ctypes.get_last_error(), "could not lock " + path)
    return kernel32, handle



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
            encoding="utf-8",
            errors="replace",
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

    def test_successful_clear_prunes_backups_keeping_newest_two(self):
        import time as _time

        os.makedirs(os.path.dirname(self.marker))
        with open(self.marker, "w", encoding="utf-8") as fh:
            fh.write("version 1.2.3 -> 1.2.4")
        seeded = []
        now = _time.time()
        for i, age_days in enumerate((3, 2, 1)):
            path = os.path.join(self.backup, "cache-backup-20200101-00000%d" % i)
            os.makedirs(path)
            with open(os.path.join(path, "sentinel.txt"), "w", encoding="utf-8") as fh:
                fh.write("old")
            stamp = now - age_days * 86400
            os.utime(path, (stamp, stamp))
            seeded.append(path)
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stdout)
        remaining = sorted(os.listdir(self.backup))
        self.assertEqual(len(remaining), 2, remaining)
        # Newest seeded backup (1 day old) survives next to the fresh one;
        # the two older seeded backups are pruned.
        self.assertIn(os.path.basename(seeded[2]), remaining)
        self.assertFalse(os.path.exists(seeded[0]))
        self.assertFalse(os.path.exists(seeded[1]))

    def test_blocked_backup_dest_retains_marker_and_exits_nonzero(self):
        if os.name != "nt":
            self.skipTest("directory handles are Windows-specific")
        os.makedirs(os.path.dirname(self.marker))
        with open(self.marker, "w", encoding="utf-8") as fh:
            fh.write("version 1.2.3 -> 1.2.4")
        kernel32, handle = _lock_directory(os.path.join(self.blitz, "Cache"))
        try:
            result = self._run()
        finally:
            kernel32.CloseHandle(handle)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertTrue(os.path.exists(self.marker))
        self.assertTrue(os.path.isdir(os.path.join(self.blitz, "Cache")))
        self.assertIn("marker retained", result.stdout)


if __name__ == "__main__":
    unittest.main()
