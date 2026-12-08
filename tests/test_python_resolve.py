"""Tests for scripts/python_resolve.ps1 (PowerShell Python discovery)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
RESOLVER = os.path.join(SCRIPTS, "python_resolve.ps1")
LAUNCHER = os.path.join(SCRIPTS, "launch_noads.ps1")

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")

STORE_STUB = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\python.exe"


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _run_powershell(script: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _resolve(cache_dir: str, timeout: int = 60) -> str | None:
    """Call Get-BlitzPython in a fresh powershell; None when it returns $null."""
    with tempfile.TemporaryDirectory() as tmp:
        script = os.path.join(tmp, "probe.ps1")
        body = (
            ". " + _ps_quote(RESOLVER) + "\n"
            "$r = Get-BlitzPython -CacheDir " + _ps_quote(cache_dir) + "\n"
            "if ($null -eq $r) { Write-Output 'RESULT:<NULL>' }\n"
            "else { Write-Output ('RESULT:' + $r) }\n"
        )
        with open(script, "w", encoding="ascii") as fh:
            fh.write(body)
        proc = _run_powershell(script, timeout=timeout)
        if proc.returncode != 0:
            raise AssertionError(
                "powershell failed (%s): %s" % (proc.returncode, proc.stderr)
            )
        for line in proc.stdout.splitlines():
            if line.startswith("RESULT:"):
                value = line[len("RESULT:"):].strip()
                return None if value == "<NULL>" else value
    raise AssertionError("resolver printed no RESULT line: %r" % proc.stdout)


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
class ResolvePythonTests(unittest.TestCase):
    def test_poisoned_cache_falls_back_to_real_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = os.path.join(tmp, "cache")
            os.makedirs(cache)
            with open(
                os.path.join(cache, "python-path.txt"), "w", encoding="ascii"
            ) as fh:
                fh.write(STORE_STUB + "\n")
            found = _resolve(cache)
        if found is None:
            self.skipTest("no real Python 3 on PATH")
        self.assertTrue(os.path.isfile(found), found)
        self.assertNotIn("WindowsApps", found)

    def test_good_cache_is_reused(self):
        real = sys.executable
        if not real or "WindowsApps" in real:
            self.skipTest("test runner interpreter is not a real Python")
        with tempfile.TemporaryDirectory() as tmp:
            cache = os.path.join(tmp, "cache")
            os.makedirs(cache)
            with open(
                os.path.join(cache, "python-path.txt"), "w", encoding="ascii"
            ) as fh:
                fh.write(real + "\n")
            found = _resolve(cache)
        self.assertIsNotNone(found)
        self.assertEqual(
            os.path.normcase(os.path.abspath(found)),
            os.path.normcase(os.path.abspath(real)),
        )

    def test_scripts_parse(self):
        paths = [p for p in (RESOLVER, LAUNCHER) if os.path.isfile(p)]
        self.assertTrue(paths)
        with tempfile.TemporaryDirectory() as tmp:
            script = os.path.join(tmp, "parse.ps1")
            quoted = ", ".join(_ps_quote(p) for p in paths)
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
            with open(script, "w", encoding="ascii") as fh:
                fh.write(body)
            proc = _run_powershell(script)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ERRORS:0", proc.stdout)


if __name__ == "__main__":
    unittest.main()
