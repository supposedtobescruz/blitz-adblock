"""Resilience tests for the wiring state and the retarget/repair scripts.

Covers the concurrency and failure-path behaviour of scripts/wiring_state.ps1,
scripts/retarget_shortcuts.ps1 and scripts/repair_shortcuts.ps1. Everything runs
against temporary directories; the tests never touch the real Desktop, Start
Menu shortcuts or Run key (all script invocations pass -SkipAutostart).
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
RETARGET = os.path.join(SCRIPTS, "retarget_shortcuts.ps1")
REPAIR = os.path.join(SCRIPTS, "repair_shortcuts.ps1")
WIRING_STATE = os.path.join(SCRIPTS, "wiring_state.ps1")

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")


def _run(args, timeout=120):
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _ps(command, timeout=120):
    return _run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        timeout=timeout,
    )


def _ps_script(path, extra_args, timeout=120):
    return _run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", path]
        + list(extra_args),
        timeout=timeout,
    )


def _com_available():
    if not POWERSHELL:
        return False
    try:
        proc = _ps("New-Object -ComObject WScript.Shell | Out-Null; Write-Output OK", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and "OK" in proc.stdout


HAS_COM = _com_available()


def _quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def _canonical(path):
    return os.path.normcase(str(Path(path).resolve()))


def _create_shortcut(lnk, target, arguments="", working_directory="", description=""):
    script = "\n".join(
        [
            "$shell = New-Object -ComObject WScript.Shell",
            "$shortcut = $shell.CreateShortcut(%s)" % _quote(lnk),
            "$shortcut.TargetPath = %s" % _quote(target),
            "$shortcut.Arguments = %s" % _quote(arguments),
            "$shortcut.WorkingDirectory = %s" % _quote(working_directory),
            "$shortcut.Description = %s" % _quote(description),
            "$shortcut.Save()",
        ]
    )
    proc = _ps(script)
    if proc.returncode != 0:
        raise AssertionError("shortcut creation failed: %s\n%s" % (proc.stdout, proc.stderr))


def _read_shortcut(lnk):
    script = "\n".join(
        [
            "$shell = New-Object -ComObject WScript.Shell",
            "$shortcut = $shell.CreateShortcut(%s)" % _quote(lnk),
            "[pscustomobject]@{",
            "    TargetPath = $shortcut.TargetPath",
            "    Arguments = $shortcut.Arguments",
            "} | ConvertTo-Json -Compress",
        ]
    )
    proc = _ps(script)
    if proc.returncode != 0:
        raise AssertionError("shortcut read failed: %s\n%s" % (proc.stdout, proc.stderr))
    return json.loads(proc.stdout)


def _read_state(path):
    with open(path, "r", encoding="utf-8-sig") as fh:
        data = json.load(fh)
    shortcuts = data.get("shortcuts") or []
    if isinstance(shortcuts, dict):
        shortcuts = [shortcuts]
    data["shortcuts"] = shortcuts
    return data


def _write_state(path, shortcuts, run_values):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"version": 1, "shortcuts": shortcuts, "runValues": run_values}, fh)


def _make_fake_blitz(tmp):
    fake_blitz_dir = os.path.join(tmp, "Blitz")
    os.makedirs(fake_blitz_dir, exist_ok=True)
    fake_exe = os.path.join(fake_blitz_dir, "Blitz.exe")
    with open(fake_exe, "wb") as fh:
        fh.write(b"")
    return fake_blitz_dir, fake_exe


def _summary_counts(proc):
    """Return the numbers from the final 'done: X ..., Y failure(s)' line."""
    lines = [line for line in proc.stdout.splitlines() if line.strip().startswith("done:")]
    if not lines:
        return None
    line = lines[-1]
    return "failure" in line.lower(), line


class WiringStateConcurrencyTests(unittest.TestCase):
    @unittest.skipUnless(POWERSHELL, "PowerShell is required")
    def test_parallel_saves_keep_all_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = os.path.join(tmp, "wiring-state.json")
            shortcut_paths = [
                os.path.join(tmp, "shortcuts", "Blitz-%d.lnk" % i) for i in range(8)
            ]
            for path in shortcut_paths:
                os.makedirs(os.path.dirname(path), exist_ok=True)

            processes = []
            for index, path in enumerate(shortcut_paths):
                command = "; ".join(
                    [
                        ". %s" % _quote(WIRING_STATE),
                        (
                            "Save-WiringShortcut -StatePath %s -Path %s -TargetPath %s"
                            % (
                                _quote(state_path),
                                _quote(path),
                                _quote("C:\\Fake\\Blitz%d.exe" % index),
                            )
                        ),
                    ]
                )
                processes.append(
                    subprocess.Popen(
                        [
                            POWERSHELL,
                            "-NoProfile",
                            "-ExecutionPolicy",
                            "Bypass",
                            "-Command",
                            command,
                        ],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    )
                )

            results = []
            for process in processes:
                stdout, stderr = process.communicate(timeout=120)
                results.append((process.returncode, stdout, stderr))
            for returncode, stdout, stderr in results:
                self.assertEqual(returncode, 0, stdout + stderr)

            state = _read_state(state_path)
            saved = {_canonical(entry["path"]) for entry in state["shortcuts"]}
            expected = {_canonical(path) for path in shortcut_paths}
            self.assertEqual(saved, expected, "lost entries: %r" % (expected - saved))
            self.assertEqual(len(state["shortcuts"]), 8)

            # .lock file intentionally remains (deleted-lock race); only
            # temp state files must be gone.
            leftovers = [name for name in os.listdir(tmp) if ".tmp-" in name]
            self.assertEqual(leftovers, [])


class WiringResilienceTests(unittest.TestCase):
    @unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
    def test_corrupt_state_aborts_retarget_without_touching_shortcut(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, fake_exe = _make_fake_blitz(tmp)
            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            lnk = os.path.join(shortcuts_dir, "Blitz.lnk")
            _create_shortcut(lnk, fake_exe, "--autostart", os.path.dirname(fake_exe), "orig")
            original = _read_shortcut(lnk)

            state_path = os.path.join(tmp, "wiring-state.json")
            with open(state_path, "w", encoding="utf-8") as fh:
                fh.write("{ this is not json")

            result = _ps_script(
                RETARGET,
                [
                    "-Base",
                    SCRIPTS,
                    "-ShortcutDirs",
                    shortcuts_dir,
                    "-StatePath",
                    state_path,
                    "-SkipAutostart",
                ],
            )

            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("FAILED", result.stdout)
            self.assertIn("corrupt", (result.stdout + result.stderr).lower())
            after = _read_shortcut(lnk)
            self.assertEqual(_canonical(after["TargetPath"]), _canonical(original["TargetPath"]))
            self.assertEqual(after["Arguments"], original["Arguments"])

    @unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
    def test_wrong_shape_state_aborts_retarget_without_touching_shortcut(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, fake_exe = _make_fake_blitz(tmp)
            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            lnk = os.path.join(shortcuts_dir, "Blitz.lnk")
            _create_shortcut(lnk, fake_exe, "--autostart", os.path.dirname(fake_exe), "orig")
            original = _read_shortcut(lnk)

            state_path = os.path.join(tmp, "wiring-state.json")
            with open(state_path, "w", encoding="utf-8") as fh:
                fh.write('{"shortcuts": 123, "runValues": []}')

            result = _ps_script(
                RETARGET,
                [
                    "-Base",
                    SCRIPTS,
                    "-ShortcutDirs",
                    shortcuts_dir,
                    "-StatePath",
                    state_path,
                    "-SkipAutostart",
                ],
            )
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("FAILED", result.stdout)
            after = _read_shortcut(lnk)
            self.assertEqual(_canonical(after["TargetPath"]), _canonical(original["TargetPath"]))
            self.assertEqual(after["Arguments"], original["Arguments"])

    @unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
    def test_readonly_first_shortcut_does_not_block_second(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_blitz_dir, fake_exe = _make_fake_blitz(tmp)
            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            first = os.path.join(shortcuts_dir, "a-readonly.lnk")
            second = os.path.join(shortcuts_dir, "b-writable.lnk")
            _create_shortcut(first, fake_exe, "--first", fake_blitz_dir, "first")
            _create_shortcut(second, fake_exe, "--second", fake_blitz_dir, "second")

            os.chmod(first, stat.S_IREAD)
            try:
                state_path = os.path.join(tmp, "wiring-state.json")
                result = _ps_script(
                    RETARGET,
                    [
                        "-Base",
                        SCRIPTS,
                        "-ShortcutDirs",
                        shortcuts_dir,
                        "-StatePath",
                        state_path,
                        "-SkipAutostart",
                    ],
                )
            finally:
                os.chmod(first, stat.S_IWRITE | stat.S_IREAD)

            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("failure(s)", result.stdout)
            self.assertIn("FAILED", result.stdout)
            has_failure, summary_line = _summary_counts(result)
            self.assertTrue(has_failure, summary_line or result.stdout)
            after_second = _read_shortcut(second)
            self.assertIn("powershell", after_second["TargetPath"].lower())
            self.assertIn("launch_noads.ps1", after_second["Arguments"])

    @unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
    def test_repair_reports_unwritable_state_and_leaves_shortcut(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_blitz_dir, fake_exe = _make_fake_blitz(tmp)
            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            lnk = os.path.join(shortcuts_dir, "Blitz.lnk")
            _create_shortcut(lnk, fake_exe, "--autostart", fake_blitz_dir, "orig")
            original = _read_shortcut(lnk)

            # The state path's parent is a regular file, so the lock directory
            # can never be created and every state save must fail.
            blocker = os.path.join(tmp, "blocker")
            with open(blocker, "wb") as fh:
                fh.write(b"not a directory")
            state_path = os.path.join(blocker, "wiring-state.json")

            result = _ps_script(
                REPAIR,
                [
                    "-Base",
                    SCRIPTS,
                    "-ShortcutDirs",
                    shortcuts_dir,
                    "-StatePath",
                    state_path,
                    "-SkipAutostart",
                ],
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("FAILED", result.stdout)
            after = _read_shortcut(lnk)
            self.assertEqual(_canonical(after["TargetPath"]), _canonical(original["TargetPath"]))
            self.assertEqual(after["Arguments"], original["Arguments"])


if __name__ == "__main__":
    unittest.main()
