"""Hermetic tests for scripts/log_rotate.ps1 (PowerShell 5.1).

A small snippet file is written to a temporary directory and executed with
-File, so no quoting games are needed. Every path lives under tempfile.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
LOG_ROTATE = os.path.join(SCRIPTS, "log_rotate.ps1")
LAUNCHER = os.path.join(SCRIPTS, "launch_noads.ps1")
POWERSHELL = shutil.which("powershell")


def _ps_quote(path: str) -> str:
    return "'" + path.replace("'", "''") + "'"


@unittest.skipUnless(POWERSHELL, "powershell not found")
class LogRotateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.log = os.path.join(self.tmp, "sync.log")

    def tearDown(self):
        self._tmp.cleanup()

    def _run_snippet(self, lines: list[str]) -> subprocess.CompletedProcess:
        script = os.path.join(self.tmp, "snippet.ps1")
        with open(script, "w", encoding="ascii") as fh:
            fh.write("\n".join(lines) + "\n")
        return subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
            capture_output=True,
            text=True,
            timeout=60,
        )

    def _write(self, path: str, text: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def _read(self, path: str) -> str:
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_large_file_rotates_to_backup_one(self):
        self._write(self.log, "x" * 500)
        result = self._run_snippet(
            [
                ". " + _ps_quote(LOG_ROTATE),
                "$r = Rotate-LogFile -Path %s -MaxBytes 100 -Backups 3" % _ps_quote(self.log),
                "Write-Output ('RESULT:' + $r)",
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("RESULT:True", result.stdout)
        self.assertFalse(os.path.exists(self.log))
        self.assertEqual(self._read(self.log + ".1"), "x" * 500)

    def test_small_file_is_untouched(self):
        self._write(self.log, "tiny")
        result = self._run_snippet(
            [
                ". " + _ps_quote(LOG_ROTATE),
                "$r = Rotate-LogFile -Path %s -MaxBytes 100 -Backups 3" % _ps_quote(self.log),
                "Write-Output ('RESULT:' + $r)",
            ]
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("RESULT:False", result.stdout)
        self.assertTrue(os.path.exists(self.log))
        self.assertFalse(os.path.exists(self.log + ".1"))

    def test_touched_scripts_parse_without_errors(self):
        script = os.path.join(self.tmp, "parse.ps1")
        quoted = ", ".join(_ps_quote(p) for p in (LOG_ROTATE, LAUNCHER))
        body = (
            "$bad = 0\n"
            "foreach ($p in @(" + quoted + ")) {\n"
            "  $tokens = $null; $errors = $null\n"
            "  [void][System.Management.Automation.Language.Parser]::ParseFile("
            "$p, [ref]$tokens, [ref]$errors)\n"
            "  foreach ($e in $errors) { Write-Output ('PARSE:' + $e.Message); $bad++ }\n"
            "}\n"
            "Write-Output ('ERRORS:' + $bad)\n"
        )
        self._write(script, body)
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ERRORS:0", result.stdout)


if __name__ == "__main__":
    unittest.main()
