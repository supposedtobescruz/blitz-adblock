"""Tests for scripts/python_resolve.ps1 (PowerShell Python discovery)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
RESOLVER = os.path.join(SCRIPTS, "python_resolve.ps1")
LAUNCHER = os.path.join(SCRIPTS, "launch_noads.ps1")

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")

STORE_STUB = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\python.exe"


def _canonical(path: str) -> str:
    # GitHub's Windows runners hand out 8.3 paths (RUNNER~1) while COM and
    # PowerShell report the long form, so compare resolved, case-folded paths.
    return os.path.normcase(str(Path(path).resolve()))


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _run_powershell(
    script: str, timeout: int = 60, env: dict | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def _resolve(
    cache_dir: str,
    timeout: int = 60,
    env: dict | None = None,
    candidates: list[str] | None = None,
    probe_timeout_ms: int | None = None,
) -> str | None:
    """Call Get-BlitzPython in a fresh powershell; None when it returns $null."""
    with tempfile.TemporaryDirectory() as tmp:
        script = os.path.join(tmp, "probe.ps1")
        candidate_arg = ""
        if candidates:
            candidate_arg = " -Candidates @(" + ", ".join(
                _ps_quote(candidate) for candidate in candidates
            ) + ")"
        if probe_timeout_ms is not None:
            candidate_arg += " -ProbeTimeoutMs %d" % probe_timeout_ms
        body = (
            "[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false\n"
            ". " + _ps_quote(RESOLVER) + "\n"
            "$r = Get-BlitzPython -CacheDir " + _ps_quote(cache_dir) + candidate_arg + "\n"
            "if ($null -eq $r) { Write-Output 'RESULT:<NULL>' }\n"
            "else { Write-Output ('RESULT:' + $r) }\n"
        )
        with open(script, "w", encoding="utf-8-sig") as fh:
            fh.write(body)
        proc = _run_powershell(script, timeout=timeout, env=env)
        if proc.returncode != 0:
            raise AssertionError(
                "powershell failed (%s): %s" % (proc.returncode, proc.stderr)
            )
        for line in proc.stdout.splitlines():
            if line.startswith("RESULT:"):
                value = line[len("RESULT:"):].strip()
                return None if value == "<NULL>" else value
    raise AssertionError("resolver printed no RESULT line: %r" % proc.stdout)


def _write_stub(directory: str, lines: list[str], name: str = "python.cmd") -> str:
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, name)
    with open(path, "w", encoding="ascii", newline="\r\n") as fh:
        fh.write("\r\n".join(lines) + "\r\n")
    return path


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
class ResolvePythonTests(unittest.TestCase):
    def _real_python(self) -> str:
        real = sys.executable
        if not real or "WindowsApps" in real:
            self.skipTest("test runner interpreter is not a real Python")
        if os.path.basename(real).lower() not in ("python.exe", "python3.exe"):
            self.skipTest("test runner interpreter is not python.exe")
        return real

    def test_broken_stub_is_skipped_and_real_python_found(self):
        real = self._real_python()
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = os.path.join(tmp, "bin")
            stub = _write_stub(
                fake_bin,
                [
                    "@echo off",
                    "chcp 65001 >nul",
                    "echo GARBAGE_NOT_A_PYTHON",
                    "exit /b 0",
                ],
            )
            env = dict(os.environ)
            env["PATH"] = os.pathsep.join(
                [fake_bin, os.path.dirname(real), env.get("PATH", "")]
            )
            found = _resolve(
                os.path.join(tmp, "cache"), env=env, candidates=["python"]
            )
        if found is None:
            self.skipTest("no real Python 3 on PATH")
        self.assertEqual(_canonical(found), _canonical(real))
        self.assertNotEqual(_canonical(found), _canonical(stub))

    def test_unicode_cache_is_utf8_and_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub_dir = os.path.join(tmp, "über")
            stub = _write_stub(
                stub_dir,
                [
                    "@echo off",
                    "chcp 65001 >nul",
                    "echo (3, 11, 0, 'final', 0)",
                    "echo %~dp0python.exe",
                    "exit /b 0",
                ],
            )
            # The resolver only accepts real interpreter names, so the wrapper
            # reports a python.exe sibling. The placeholder exists but is not
            # a working interpreter: the cached-path probe fails and resolution
            # falls back to the PATH wrapper, which reports the same path.
            exe = os.path.join(stub_dir, "python.exe")
            with open(exe, "wb"):
                pass
            cache = os.path.join(tmp, "cache-ñ")
            env = dict(os.environ)
            env["PATH"] = stub_dir + os.pathsep + env.get("PATH", "")
            env["PYTHONUTF8"] = "1"
            found = _resolve(cache, env=env, candidates=["python"])
            self.assertIsNotNone(found)
            self.assertEqual(_canonical(found), _canonical(exe))
            self.assertTrue(any(ord(ch) > 127 for ch in found), found)

            cache_file = os.path.join(cache, "python-path.txt")
            self.assertTrue(os.path.isfile(cache_file))
            with open(cache_file, "rb") as fh:
                raw = fh.read()
            stored = raw.decode("utf-8-sig").strip()
            self.assertEqual(stored, found)

            again = _resolve(cache, env=env, candidates=["python"])
            self.assertEqual(again, found)
            self.assertTrue(os.path.isfile(cache_file))
    def test_old_version_candidate_rejected_and_never_cached(self):
        real = self._real_python()
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = os.path.join(tmp, "oldbin")
            _write_stub(
                fake_bin,
                [
                    "@echo off",
                    "echo (3, 8, 10, 'final', 0)",
                    "echo %~dp0python.exe",
                    "exit /b 0",
                ],
            )
            with open(os.path.join(fake_bin, "python.exe"), "wb"):
                pass
            cache = os.path.join(tmp, "cache")
            env = dict(os.environ)
            env["PATH"] = os.pathsep.join(
                [fake_bin, os.path.dirname(real), env.get("PATH", "")]
            )
            found = _resolve(cache, env=env, candidates=["python"])
            self.assertIsNotNone(found)
            self.assertEqual(_canonical(found), _canonical(real))
            with open(os.path.join(cache, "python-path.txt"), encoding="utf-8-sig") as fh:
                self.assertEqual(_canonical(fh.read().strip()), _canonical(real))

    def test_sleeping_candidate_times_out_and_real_python_found(self):
        import time as _time

        real = self._real_python()
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = os.path.join(tmp, "slowbin")
            _write_stub(
                fake_bin,
                [
                    "@echo off",
                    "ping -n 12 127.0.0.1 >nul",
                    "echo (3, 11, 0, 'final', 0)",
                    "echo %~dp0python.exe",
                    "exit /b 0",
                ],
            )
            env = dict(os.environ)
            env["PATH"] = os.pathsep.join(
                [fake_bin, os.path.dirname(real), env.get("PATH", "")]
            )
            started = _time.monotonic()
            found = _resolve(
                os.path.join(tmp, "cache"), env=env, candidates=["python"],
                probe_timeout_ms=1000,
            )
            elapsed = _time.monotonic() - started
        self.assertIsNotNone(found)
        self.assertEqual(_canonical(found), _canonical(real))
        self.assertLess(elapsed, 30)

    def test_verbose_candidate_over_pipe_buffer_completes_fast(self):
        import time as _time

        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = os.path.join(tmp, "verbosbin")
            stub = _write_stub(
                fake_bin,
                [
                    "@echo off",
                    "for /L %%i in (1,1,300) do echo PADDING-%%i-abcdefghijklmnopqrstuvwxyz0123456789",
                    "echo (3, 11, 0, 'final', 0)",
                    "echo %~dp0python.exe",
                    "exit /b 0",
                ],
            )
            fake_exe = os.path.join(fake_bin, "python.exe")
            with open(fake_exe, "wb"):
                pass
            real_dir = os.path.dirname(sys.executable)
            env = dict(os.environ)
            env["PATH"] = os.pathsep.join([fake_bin, real_dir, env.get("PATH", "")])
            started = _time.monotonic()
            found = _resolve(
                os.path.join(tmp, "cache"), env=env, candidates=["python"],
                probe_timeout_ms=15000,
            )
            elapsed = _time.monotonic() - started
        self.assertIsNotNone(found)
        self.assertEqual(_canonical(found), _canonical(fake_exe))
        self.assertLess(elapsed, 20)

    def test_cache_write_is_atomic_and_read_is_guarded(self):
        with open(RESOLVER, encoding="utf-8") as fh:
            source = fh.read()
        self.assertIn("StandardOutput.ReadToEndAsync()", source)
        self.assertIn("StandardError.ReadToEndAsync()", source)
        self.assertIn("$cacheFile + '.tmp-'", source)
        self.assertIn("Move-Item -LiteralPath $tempFile -Destination $cacheFile -Force", source)
        self.assertIn("Get-Content -LiteralPath $cacheFile -Raw -Encoding UTF8 -ErrorAction Stop", source)

    def test_probe_uses_bounded_process_execution(self):
        with open(RESOLVER, encoding="utf-8") as fh:
            source = fh.read()
        self.assertIn("Diagnostics.Process", source)
        self.assertIn("WaitForExit($TimeoutMs)", source)
        self.assertIn(".Kill()", source)
        self.assertIn("sys.version_info", source)
        self.assertIn("$minor -ge 9", source)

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
        self.assertEqual(_canonical(found), _canonical(real))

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
