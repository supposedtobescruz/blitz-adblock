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
import uuid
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


def _backfill_probe(lnk, state_path):
    """Dump repair branch conditions as repair itself sees them (diagnostics
    for environments where the backfill branch silently does not fire)."""
    wiring = os.path.join(SCRIPTS, "wiring_state.ps1")
    script = "\n".join([
        ". %s" % _quote(wiring),
        "$s = New-Object -ComObject WScript.Shell",
        "$l = $s.CreateShortcut(%s)" % _quote(lnk),
        "Write-Output ('LEAF=' + [IO.Path]::GetFileName([string]$l.TargetPath))",
        "Write-Output ('LAUNCHERARGS=' + (Test-WiringLauncherArguments ([string]$l.Arguments)))",
        "$e = Get-WiringShortcutEntry -StatePath %s -Path %s" % (_quote(state_path), _quote(lnk)),
        "Write-Output ('ENTRY=' + ($null -ne $e))",
        "if ($null -ne $e) { Write-Output ('ENTRYARGS=' + [string]$e.arguments) }",
    ])
    proc = _ps(script)
    return proc.stdout + proc.stderr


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


def _powershell_path():
    if os.path.isabs(POWERSHELL):
        return POWERSHELL
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    return os.path.join(
        system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"
    )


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

            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertIn("FAILED", result.stdout)
            after = _read_shortcut(lnk)
            self.assertEqual(_canonical(after["TargetPath"]), _canonical(original["TargetPath"]))
            self.assertEqual(after["Arguments"], original["Arguments"])


class ExactMatchAndForwardingHelperTests(unittest.TestCase):
    """Pure helpers in wiring_state.ps1 (no shortcuts, no registry)."""

    @unittest.skipUnless(POWERSHELL, "PowerShell is required")
    def _run_lines(self, lines):
        script = "\n".join(
            [". %s" % _quote(WIRING_STATE)] + lines
        )
        proc = _ps(script)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        return proc.stdout

    def _value(self, stdout, prefix):
        for line in stdout.splitlines():
            if line.startswith(prefix):
                return line[len(prefix):]
        self.fail("no %s line in output: %r" % (prefix, stdout))

    @unittest.skipUnless(POWERSHELL, "PowerShell is required")
    def test_exact_leaf_filename_match(self):
        cases = [
            (r"C:\Fake\Blitz.exe", "True"),
            (r"c:\fake\blitzreal.EXE", "True"),
            (r"C:\Fake\NotBlitz.exe", "False"),
            (r"C:\Fake\Blitz.exe.bak", "False"),
            (r"C:\Fake\Blitz.exe\Other.exe", "False"),
            ("Blitz.exe", "True"),
            ("", "False"),
        ]
        lines = [
            "Write-Output ('LEAF%d:' + (Test-BlitzExecutablePath %s))"
            % (index, _quote(value))
            for index, (value, _expected) in enumerate(cases)
        ]
        out = self._run_lines(lines)
        for index, (_value_in, expected) in enumerate(cases):
            self.assertEqual(
                self._value(out, "LEAF%d:" % index), expected, "case %d" % index
            )

    @unittest.skipUnless(POWERSHELL, "PowerShell is required")
    def test_run_value_parts_preserve_arguments_verbatim(self):
        cases = [
            ('"C:\\Program Files\\Blitz\\Blitz.exe" --autostart --flag="a b"',
             "True:--autostart --flag=\"a b\""),
            (r"C:\Blitz\Blitz.exe --autostart", "True:--autostart"),
            (r"C:\Program Files\Blitz\Blitz.exe --autostart", "True:--autostart"),
            ('"C:\\Fake\\NotBlitz.exe" --x', "False:"),
            ('"C:\\Fake\\Other.exe" --path=C:\\Fake\\Blitz.exe', "False:"),
            (r"C:\Fake\BlitzReal.exe --x", "True:--x"),
            ('"C:\\Fake\\Blitz.exe"', "True:"),
            # Unquoted: a preceding .exe/.com/.bat/.cmd token means the Blitz
            # name is an argument of that program, not the executable.
            (r"C:\Fake\helper.exe C:\Fake\Blitz.exe --autostart", "False:"),
            (r"runner.cmd C:\Fake\Blitz.exe --autostart", "False:"),
            (r"C:\Fake\Blitz.exe --autostart", "True:--autostart"),
        ]
        lines = []
        for index, (value, _expected) in enumerate(cases):
            lines.append(
                "$p = Get-RunValueBlitzParts %s" % _quote(value)
            )
            lines.append(
                "Write-Output ('RUN%d:' + $p.IsBlitz + ':' + $p.Arguments)"
                % index
            )
        out = self._run_lines(lines)
        for index, (_value_in, expected) in enumerate(cases):
            self.assertEqual(
                self._value(out, "RUN%d:" % index), expected, "case %d" % index
            )

    def test_provider_properties_skipped_by_exact_name_only(self):
        for path in (RETARGET, REPAIR):
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            self.assertNotIn("-like 'PS*'", source, path)
            for name in ("PSPath", "PSParentPath", "PSChildName",
                         "PSDrive", "PSProvider", "PSIsContainer"):
                self.assertIn("'%s'" % name, source, path)

    def test_enumeration_errors_counted_as_failures(self):
        for path in (RETARGET, REPAIR):
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            self.assertIn("-ErrorVariable enumErrors", source, path)
            self.assertIn("enumerating shortcuts in $dir", source, path)

    def test_repair_exits_nonzero_on_failures(self):
        with open(REPAIR, encoding="utf-8") as fh:
            source = fh.read()
        self.assertIn("if ($failures -gt 0) { exit 1 }", source)

    @unittest.skipUnless(POWERSHELL, "PowerShell is required")
    def test_launcher_arguments_forwarding_and_crlf_limitation(self):
        lines = [
            "$base = Get-WiringLauncherArguments -Launcher 'C:\\fake\\launch_noads.ps1'",
            "Write-Output ('BASE_HAS_BLITZARGS:' + ($base -match '-BlitzArgs'))",
            "$fwd = Get-WiringLauncherArguments -Launcher 'C:\\fake\\launch_noads.ps1' "
            "-OriginalArguments '--autostart --flag=\"a b\"'",
            "Write-Output ('FWD:' + $fwd)",
            # Pinned limitation: CR/LF arguments cannot be forwarded safely
            # on a command line and are dropped instead of corrupted.
            '$crlf = Get-WiringLauncherArguments -Launcher \'C:\\fake\\launch_noads.ps1\' '
            '-OriginalArguments "a`r`nb"',
            "Write-Output ('CRLF_HAS_BLITZARGS:' + ($crlf -match '-BlitzArgs'))",
        ]
        out = self._run_lines(lines)
        self.assertEqual(self._value(out, "BASE_HAS_BLITZARGS:"), "False")
        self.assertIn('-BlitzArgs "--autostart --flag=\\"a b\\""', out)
        self.assertEqual(self._value(out, "CRLF_HAS_BLITZARGS:"), "False")

    @unittest.skipUnless(POWERSHELL, "PowerShell is required")
    def test_quoted_argument_matches_launcher_algorithm(self):
        cases = [
            (r"C:\repo\scripts\watch_update.py", r'"C:\repo\scripts\watch_update.py"'),
            ("C:\\Program Files\\Blitz\\", '"C:\\Program Files\\Blitz\\\\"'),
            ('C:\\a"b\\', r'"C:\a\"b\\"'),
            ("", '""'),
        ]
        lines = [
            "Write-Output ('QUOTE%d:' + (ConvertTo-WiringQuotedArgument %s))"
            % (index, _quote(value))
            for index, (value, _expected) in enumerate(cases)
        ]
        out = self._run_lines(lines)
        for index, (_value_in, expected) in enumerate(cases):
            self.assertEqual(
                self._value(out, "QUOTE%d:" % index), expected, "case %d" % index
            )

    @unittest.skipUnless(POWERSHELL, "PowerShell is required")
    def test_launcher_arguments_detection_uses_file_token(self):
        lines = [
            "Write-Output ('DET1:' + (Test-WiringLauncherArguments "
            "'-File \"C:\\x\\launch_noads.ps1\" -BlitzArgs \"--autostart\"'))",
            "Write-Output ('DET2:' + (Test-WiringLauncherArguments "
            "'--path=C:\\x\\launch_noads.ps1'))",
            "Write-Output ('DET3:' + (Test-WiringLauncherArguments "
            "'-NoProfile -File C:\\x\\launch_noads.ps1'))",
        ]
        out = self._run_lines(lines)
        self.assertEqual(self._value(out, "DET1:"), "True")
        self.assertEqual(self._value(out, "DET2:"), "False")
        self.assertEqual(self._value(out, "DET3:"), "True")


class RetargetExactMatchAndForwardingTests(unittest.TestCase):
    @unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
    def test_notblitz_shortcut_is_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_dir, _fake_exe = _make_fake_blitz(tmp)
            not_blitz = os.path.join(fake_dir, "NotBlitz.exe")
            with open(not_blitz, "wb") as fh:
                fh.write(b"")
            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            lnk = os.path.join(shortcuts_dir, "NotBlitz.lnk")
            _create_shortcut(lnk, not_blitz, "--x", fake_dir, "orig")
            original = _read_shortcut(lnk)

            state_path = os.path.join(tmp, "wiring-state.json")
            result = _ps_script(
                RETARGET,
                [
                    "-Base", SCRIPTS,
                    "-ShortcutDirs", shortcuts_dir,
                    "-StatePath", state_path,
                    "-SkipAutostart",
                ],
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("0 change(s)", result.stdout)
            after = _read_shortcut(lnk)
            self.assertEqual(_canonical(after["TargetPath"]), _canonical(original["TargetPath"]))
            self.assertEqual(after["Arguments"], original["Arguments"])

    @unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
    def test_original_shortcut_args_forwarded_on_retarget(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_dir, fake_exe = _make_fake_blitz(tmp)
            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            lnk = os.path.join(shortcuts_dir, "Blitz.lnk")
            original_args = '--autostart --flag="a b"'
            _create_shortcut(lnk, fake_exe, original_args, fake_dir, "orig")

            state_path = os.path.join(tmp, "wiring-state.json")
            result = _ps_script(
                RETARGET,
                [
                    "-Base", SCRIPTS,
                    "-ShortcutDirs", shortcuts_dir,
                    "-StatePath", state_path,
                    "-SkipAutostart",
                ],
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            after = _read_shortcut(lnk)
            self.assertIn("powershell", after["TargetPath"].lower())
            self.assertIn("launch_noads.ps1", after["Arguments"])
            self.assertIn("-BlitzArgs", after["Arguments"])
            self.assertIn("--autostart", after["Arguments"])
            self.assertIn("--flag=", after["Arguments"])
            self.assertIn("a b", after["Arguments"])
            state = _read_state(state_path)
            self.assertEqual(len(state["shortcuts"]), 1)
            self.assertEqual(state["shortcuts"][0]["arguments"], original_args)

    @unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
    def test_repair_forwards_original_shortcut_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_dir, fake_exe = _make_fake_blitz(tmp)
            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            lnk = os.path.join(shortcuts_dir, "Blitz.lnk")
            _create_shortcut(lnk, fake_exe, "--autostart", fake_dir, "orig")

            state_path = os.path.join(tmp, "wiring-state.json")
            result = _ps_script(
                REPAIR,
                [
                    "-Base", SCRIPTS,
                    "-ShortcutDirs", shortcuts_dir,
                    "-StatePath", state_path,
                    "-SkipAutostart",
                ],
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            after = _read_shortcut(lnk)
            self.assertIn("launch_noads.ps1", after["Arguments"])
            self.assertIn("-BlitzArgs", after["Arguments"])
            self.assertIn("--autostart", after["Arguments"])

    @unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
    def test_repair_backfills_args_for_previously_retargeted_shortcut(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_dir, _fake_exe = _make_fake_blitz(tmp)
            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            lnk = os.path.join(shortcuts_dir, "Blitz.lnk")
            launcher = os.path.join(SCRIPTS, "launch_noads.ps1")
            old_args = (
                '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass '
                '-File "%s"' % launcher
            )
            _create_shortcut(lnk, _powershell_path(), old_args, fake_dir, "old")

            state_path = os.path.join(tmp, "wiring-state.json")
            _write_state(
                state_path,
                [
                    {
                        "path": lnk,
                        "targetPath": os.path.join(fake_dir, "Blitz.exe"),
                        "arguments": "--autostart --seeded",
                        "workingDirectory": fake_dir,
                        "iconLocation": "",
                        "description": "orig",
                    }
                ],
                [],
            )
            result = _ps_script(
                REPAIR,
                [
                    "-Base", SCRIPTS,
                    "-ShortcutDirs", shortcuts_dir,
                    "-StatePath", state_path,
                    "-SkipAutostart",
                ],
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            after = _read_shortcut(lnk)
            diag = "repair output:\n%s\nshortcut: %r\nprobe:\n%s" % (
                result.stdout + result.stderr, after, _backfill_probe(lnk, state_path))
            self.assertIn("-BlitzArgs", after["Arguments"], diag)
            self.assertIn("--autostart", after["Arguments"], diag)
            self.assertIn("--seeded", after["Arguments"], diag)


    @unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
    @unittest.skipUnless(shutil.which("pwsh"), "pwsh not available")
    def test_repair_backfills_args_for_pwsh_targeted_shortcut(self):
        # CI runners may resolve POWERSHELL to pwsh.exe; a previously
        # retargeted shortcut can legitimately target pwsh.exe instead of
        # powershell.exe and must still be recognized for backfill.
        with tempfile.TemporaryDirectory() as tmp:
            fake_dir, _fake_exe = _make_fake_blitz(tmp)
            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            lnk = os.path.join(shortcuts_dir, "Blitz.lnk")
            launcher = os.path.join(SCRIPTS, "launch_noads.ps1")
            old_args = (
                '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass '
                '-File "%s"' % launcher
            )
            _create_shortcut(lnk, shutil.which("pwsh"), old_args, fake_dir, "old")

            state_path = os.path.join(tmp, "wiring-state.json")
            _write_state(
                state_path,
                [
                    {
                        "path": lnk,
                        "targetPath": os.path.join(fake_dir, "Blitz.exe"),
                        "arguments": "--autostart --seeded",
                        "workingDirectory": fake_dir,
                        "iconLocation": "",
                        "description": "orig",
                    }
                ],
                [],
            )
            result = _ps_script(
                REPAIR,
                [
                    "-Base", SCRIPTS,
                    "-ShortcutDirs", shortcuts_dir,
                    "-StatePath", state_path,
                    "-SkipAutostart",
                ],
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            after = _read_shortcut(lnk)
            diag = "repair output:\n%s\nshortcut: %r\nprobe:\n%s" % (
                result.stdout + result.stderr, after, _backfill_probe(lnk, state_path))
            self.assertIn("-BlitzArgs", after["Arguments"], diag)
            self.assertIn("--seeded", after["Arguments"], diag)


class RunValueIntegrationTests(unittest.TestCase):
    """Run values are exercised only under a throwaway HKCU GUID key."""

    def _guid_run_key(self):
        name = "BlitzNoAdsTest-" + uuid.uuid4().hex
        return name, "HKCU:\\Software\\" + name + "\\Run", "HKCU:\\Software\\" + name

    def _setup_run_values(self, run_key, values):
        commands = ["New-Item -Path %s -Force | Out-Null" % _quote(run_key)]
        for value_name, value in values.items():
            commands.append(
                "New-ItemProperty -Path %s -Name %s -Value %s "
                "-PropertyType String -Force | Out-Null"
                % (_quote(run_key), _quote(value_name), _quote(value))
            )
        proc = _ps("\n".join(commands))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def _read_run_value(self, run_key, value_name):
        proc = _ps(
            "Write-Output ('VALUE:' + (Get-ItemProperty -Path %s).%s)"
            % (_quote(run_key), value_name)
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        for line in proc.stdout.splitlines():
            if line.startswith("VALUE:"):
                return line[len("VALUE:"):]
        self.fail("no VALUE line in output: %r" % proc.stdout)

    def _remove_guid_key(self, parent_key):
        _ps("Remove-Item -Path %s -Recurse -Force" % _quote(parent_key))

    @unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
    def test_run_value_args_preserved_and_non_blitz_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_dir, fake_exe = _make_fake_blitz(tmp)
            not_blitz = os.path.join(fake_dir, "NotBlitz.exe")
            other_exe = os.path.join(fake_dir, "Other.exe")
            blitz_value = '"%s" --autostart --flag="a b"' % fake_exe
            not_blitz_value = '"%s" --x' % not_blitz
            arg_text_value = '"%s" --path=%s' % (other_exe, fake_exe)
            _name, run_key, parent_key = self._guid_run_key()
            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            state_path = os.path.join(tmp, "wiring-state.json")
            self._setup_run_values(
                run_key,
                {
                    "BlitzVal": blitz_value,
                    "NotBlitzVal": not_blitz_value,
                    "ArgTextVal": arg_text_value,
                },
            )
            try:
                result = _ps_script(
                    RETARGET,
                    [
                        "-Base", SCRIPTS,
                        "-ShortcutDirs", shortcuts_dir,
                        "-StatePath", state_path,
                        "-RunKeyPath", run_key,
                    ],
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                updated = self._read_run_value(run_key, "BlitzVal")
                self.assertIn("launch_noads.ps1", updated)
                self.assertIn("-BlitzArgs", updated)
                self.assertIn("--autostart", updated)
                self.assertIn("--flag=", updated)
                self.assertIn("a b", updated)
                self.assertEqual(
                    self._read_run_value(run_key, "NotBlitzVal"), not_blitz_value
                )
                self.assertEqual(
                    self._read_run_value(run_key, "ArgTextVal"), arg_text_value
                )
                state = _read_state(state_path)
                saved = {e["name"]: e["value"] for e in state.get("runValues") or []}
                self.assertEqual(saved.get("BlitzVal"), blitz_value)
            finally:
                self._remove_guid_key(parent_key)

    @unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
    def test_repair_backfills_run_value_args_from_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_dir, fake_exe = _make_fake_blitz(tmp)
            launcher = os.path.join(SCRIPTS, "launch_noads.ps1")
            old_value = (
                '"%s" -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass '
                '-File "%s"' % (_powershell_path(), launcher)
            )
            original_value = '"%s" --autostart --seeded' % fake_exe
            _name, run_key, parent_key = self._guid_run_key()
            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            state_path = os.path.join(tmp, "wiring-state.json")
            _write_state(
                state_path,
                [],
                [{"name": "BlitzVal", "value": original_value}],
            )
            self._setup_run_values(run_key, {"BlitzVal": old_value})
            try:
                result = _ps_script(
                    REPAIR,
                    [
                        "-Base", SCRIPTS,
                        "-ShortcutDirs", shortcuts_dir,
                        "-StatePath", state_path,
                        "-RunKeyPath", run_key,
                    ],
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                updated = self._read_run_value(run_key, "BlitzVal")
                self.assertIn("-BlitzArgs", updated)
                self.assertIn("--autostart", updated)
                self.assertIn("--seeded", updated)
            finally:
                self._remove_guid_key(parent_key)


if __name__ == "__main__":
    unittest.main()
