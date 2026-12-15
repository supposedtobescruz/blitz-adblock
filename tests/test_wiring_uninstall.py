"""Round-trip tests for the JSON wiring state and scripts/uninstall.ps1.

Everything runs against temporary directories and a per-test HKCU harness key.
The tests never touch the real Desktop, Start Menu shortcuts or Run key.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
RETARGET = os.path.join(SCRIPTS, "retarget_shortcuts.ps1")
UNINSTALL = os.path.join(SCRIPTS, "uninstall.ps1")

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")


def _run(args, timeout=180):
    return subprocess.run(
        args,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _ps(command, timeout=180):
    return _run(
        [
            POWERSHELL,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            command,
        ],
        timeout=timeout,
    )


def _ps_script(path, extra_args, timeout=180):
    # Product scripts are spawned with RemoteSigned since #60; prove the
    # uninstall/repair scripts still run unsigned from a local checkout.
    return _run(
        [
            POWERSHELL,
            "-NoProfile",
            "-ExecutionPolicy",
            "RemoteSigned",
            "-File",
            path,
        ]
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
    # GitHub's Windows runners hand out 8.3 paths (RUNNER~1) while COM and
    # PowerShell report the long form, so compare resolved, case-folded paths.
    return os.path.normcase(str(Path(path).resolve()))


def _create_shortcut(lnk, target, arguments, working_directory, description):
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
    run_values = data.get("runValues") or []
    if isinstance(run_values, dict):
        run_values = [run_values]
    data["shortcuts"] = shortcuts
    data["runValues"] = run_values
    return data


def _write_state(path, shortcuts, run_values):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(
            {"version": 1, "shortcuts": shortcuts, "runValues": run_values},
            fh,
        )


def _read_registry_value(key, name):
    script = "Write-Output ([string](Get-ItemPropertyValue -Path %s -Name %s))" % (
        _quote(key),
        _quote(name),
    )
    proc = _ps(script)
    if proc.returncode != 0:
        raise AssertionError("registry read failed: %s\n%s" % (proc.stdout, proc.stderr))
    return proc.stdout.rstrip("\r\n")


@unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
class WiringUninstallTests(unittest.TestCase):
    def _unique_launcher_name(self):
        # Never the real "Blitz (no ads)" name: the test must not touch the Desktop.
        return "BlitzWireTest-" + uuid.uuid4().hex

    def _isolation_args(self, tmp):
        # uninstall.ps1 defaults to the real Start Menu, Blitz hardlink dir and
        # both HKLM IFEO roots. Redirect all of them so a developer machine with
        # a real install is never modified by these tests.
        return [
            "-StartMenuDir",
            os.path.join(tmp, "startmenu-never-created"),
            "-IfeoRootPath",
            "HKCU:\\Software\\BlitzNoAdsTestIfeo" + uuid.uuid4().hex,
            "-BlitzInstallDir",
            os.path.join(tmp, "Blitz"),
            "-UninstallKeyPath",
            "HKCU:\\Software\\BlitzNoAdsTestUninstall" + uuid.uuid4().hex,
            "-SkipAppTreeRemoval",
        ]

    def test_shortcut_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_blitz_dir = os.path.join(tmp, "Blitz")
            os.makedirs(fake_blitz_dir)
            fake_exe = os.path.join(fake_blitz_dir, "Blitz.exe")
            with open(fake_exe, "wb") as fh:
                fh.write(b"")

            shortcuts_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcuts_dir)
            lnk = os.path.join(shortcuts_dir, "Blitz.lnk")
            _create_shortcut(
                lnk,
                fake_exe,
                "--autostart",
                fake_blitz_dir,
                "original fake shortcut",
            )

            state_path = os.path.join(tmp, "wiring-state.json")
            retarget = _ps_script(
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
            self.assertEqual(retarget.returncode, 0, retarget.stderr)

            retargeted = _read_shortcut(lnk)
            self.assertIn("powershell", retargeted["TargetPath"].lower())
            self.assertIn("launch_noads.ps1", retargeted["Arguments"])

            state = _read_state(state_path)
            self.assertEqual(len(state["shortcuts"]), 1)
            entry = state["shortcuts"][0]
            self.assertEqual(_canonical(entry["path"]), _canonical(lnk))
            self.assertEqual(_canonical(entry["targetPath"]), _canonical(fake_exe))
            self.assertEqual(entry["arguments"], "--autostart")
            self.assertEqual(entry["description"], "original fake shortcut")

            dry_run_name = self._unique_launcher_name()
            dry = _ps_script(
                UNINSTALL,
                [
                    "-StatePath",
                    state_path,
                    "-DryRun",
                    "-LauncherShortcutName",
                    dry_run_name,
                ] + self._isolation_args(tmp),
            )
            self.assertEqual(dry.returncode, 0, dry.stderr)
            still_wired = _read_shortcut(lnk)
            self.assertEqual(
                _canonical(still_wired["TargetPath"]),
                _canonical(retargeted["TargetPath"]),
            )
            self.assertEqual(still_wired["Arguments"], retargeted["Arguments"])
            self.assertTrue(os.path.exists(state_path))

            real = _ps_script(
                UNINSTALL,
                [
                    "-StatePath",
                    state_path,
                    "-LauncherShortcutName",
                    dry_run_name,
                ] + self._isolation_args(tmp),
            )
            self.assertEqual(real.returncode, 0, real.stdout + real.stderr)

            restored = _read_shortcut(lnk)
            self.assertEqual(_canonical(restored["TargetPath"]), _canonical(fake_exe))
            self.assertEqual(restored["Arguments"], "--autostart")
            self.assertFalse(os.path.exists(state_path))
            archives = glob.glob(os.path.join(tmp, "wiring-state.restored-*.json"))
            self.assertEqual(len(archives), 1)

            second = _ps_script(
                UNINSTALL,
                [
                    "-StatePath",
                    state_path,
                    "-LauncherShortcutName",
                    dry_run_name,
                ] + self._isolation_args(tmp),
            )
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            self.assertIn("nothing to restore", second.stdout.lower())

    def test_run_value_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            harness_key = "HKCU:\\Software\\BlitzNoAdsTestHarness" + uuid.uuid4().hex
            value_name = "BlitzNoAdsTest"
            original_value = '"' + os.path.join(tmp, "Blitz.exe") + '" --autostart'
            launcher_value = (
                '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"'
                ' -NoProfile -File "'
                + os.path.join(SCRIPTS, "launch_noads.ps1")
                + '"'
            )
            state_path = os.path.join(tmp, "wiring-state.json")
            _write_state(
                state_path,
                [],
                [{"name": value_name, "value": original_value}],
            )

            try:
                setup_script = "\n".join(
                    [
                        "$key = %s" % _quote(harness_key),
                        "New-Item -Path $key -Force | Out-Null",
                        "New-ItemProperty -Path $key -Name %s -Value %s "
                        "-PropertyType String -Force | Out-Null"
                        % (_quote(value_name), _quote(launcher_value)),
                    ]
                )
                setup = _ps(setup_script)
                self.assertEqual(setup.returncode, 0, setup.stderr)

                uninstall = _ps_script(
                    UNINSTALL,
                    [
                        "-StatePath",
                        state_path,
                        "-RunKey",
                        harness_key,
                        "-LauncherShortcutName",
                        self._unique_launcher_name(),
                    ] + self._isolation_args(tmp),
                )
                self.assertEqual(uninstall.returncode, 0, uninstall.stdout + uninstall.stderr)

                self.assertEqual(
                    _read_registry_value(harness_key, value_name),
                    original_value,
                )
                self.assertFalse(os.path.exists(state_path))
                self.assertEqual(
                    len(glob.glob(os.path.join(tmp, "wiring-state.restored-*.json"))),
                    1,
                )
            finally:
                cleanup = "Remove-Item -LiteralPath %s -Recurse -Force -ErrorAction SilentlyContinue" % _quote(
                    harness_key
                )
                _ps(cleanup)


    def test_hosts_revert_failure_blocks_state_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = os.path.join(tmp, "sandbox")
            sandbox_scripts = os.path.join(sandbox, "scripts")
            os.makedirs(sandbox_scripts)
            shutil.copy2(UNINSTALL, os.path.join(sandbox_scripts, "uninstall.ps1"))
            shutil.copy2(
                os.path.join(SCRIPTS, "wiring_state.ps1"),
                os.path.join(sandbox_scripts, "wiring_state.ps1"),
            )
            with open(
                os.path.join(sandbox_scripts, "hosts_revert.ps1"),
                "w",
                encoding="ascii",
            ) as fh:
                fh.write("Write-Output 'stub hosts revert'\nexit 9\n")

            state_path = os.path.join(sandbox, "wiring-state.json")
            _write_state(state_path, [], [])

            result = _ps_script(
                os.path.join(sandbox_scripts, "uninstall.ps1"),
                [
                    "-Base",
                    sandbox_scripts,
                    "-StatePath",
                    state_path,
                    "-RevertHosts",
                    "-LauncherShortcutName",
                    self._unique_launcher_name(),
                ] + self._isolation_args(tmp),
            )
            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
            self.assertTrue(os.path.exists(state_path))
            self.assertEqual(
                glob.glob(os.path.join(sandbox, "wiring-state.restored-*.json")), []
            )
            self.assertIn(
                "failure",
                (result.stdout + result.stderr).lower(),
            )

    def test_uninstall_refuses_source_tree_without_install_markers(self):
        # Issue #68: a tree with source markers (pyproject.toml + domains.txt)
        # but no install markers (wrapper config / wiring state) is never
        # deleted by the registered uninstaller; the deletion is refused and
        # every file stays intact for a retry.
        with tempfile.TemporaryDirectory() as tmp:
            fake = os.path.join(tmp, "fake-source")
            fake_scripts = os.path.join(fake, "scripts")
            os.makedirs(fake_scripts)
            shutil.copy2(UNINSTALL, os.path.join(fake_scripts, "uninstall.ps1"))
            shutil.copy2(
                os.path.join(SCRIPTS, "wiring_state.ps1"),
                os.path.join(fake_scripts, "wiring_state.ps1"),
            )
            shutil.copy2(
                os.path.join(ROOT, "pyproject.toml"), os.path.join(fake, "pyproject.toml")
            )
            shutil.copy2(os.path.join(ROOT, "domains.txt"), os.path.join(fake, "domains.txt"))

            result = _ps_script(
                os.path.join(fake_scripts, "uninstall.ps1"),
                [
                    "-Base",
                    fake_scripts,
                    "-StatePath",
                    os.path.join(tmp, "missing-state.json"),
                    "-LauncherShortcutName",
                    self._unique_launcher_name(),
                    "-StartMenuDir",
                    os.path.join(tmp, "startmenu-never-created"),
                    "-IfeoRootPath",
                    "HKCU:\\Software\\BlitzNoAdsTestIfeo" + uuid.uuid4().hex,
                    "-BlitzInstallDir",
                    os.path.join(tmp, "Blitz"),
                    "-UninstallKeyPath",
                    "HKCU:\\Software\\BlitzNoAdsTestUninstall" + uuid.uuid4().hex,
                ],
            )
            output = result.stdout + result.stderr
            self.assertEqual(result.returncode, 1, output)
            self.assertIn("without installed markers", output)
            for rel in (
                "pyproject.toml",
                "domains.txt",
                os.path.join("scripts", "uninstall.ps1"),
                os.path.join("scripts", "wiring_state.ps1"),
            ):
                self.assertTrue(
                    os.path.isfile(os.path.join(fake, rel)),
                    "refused tree lost a file: %s" % rel,
                )

    def test_uninstall_removes_registration_and_app_tree(self):
        # Registered uninstaller completeness: its own HKCU key is removed and
        # the app tree (everything except the running script, then the rest
        # via a detached helper) is gone. A rerun from a surviving copy is a
        # safe no-op.
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = os.path.join(tmp, "sandbox-app")
            sandbox_scripts = os.path.join(sandbox, "scripts")
            os.makedirs(sandbox_scripts)
            shutil.copy2(UNINSTALL, os.path.join(sandbox_scripts, "uninstall.ps1"))
            shutil.copy2(
                os.path.join(SCRIPTS, "wiring_state.ps1"),
                os.path.join(sandbox_scripts, "wiring_state.ps1"),
            )
            build_dir = os.path.join(sandbox, "build")
            os.makedirs(build_dir)
            state_path = os.path.join(build_dir, "wiring-state.json")
            _write_state(state_path, [], [])

            key = "HKCU:\\Software\\BlitzNoAdsTest" + uuid.uuid4().hex
            setup_script = "\n".join(
                [
                    "New-Item -Path %s -Force | Out-Null" % _quote(key),
                    "New-ItemProperty -Path %s -Name DisplayName -Value 'Blitz NoAds' "
                    "-PropertyType String -Force | Out-Null" % _quote(key),
                    "New-ItemProperty -Path %s -Name UninstallString -Value %s "
                    "-PropertyType String -Force | Out-Null"
                    % (
                        _quote(key),
                        _quote(
                            '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"'
                            ' -File "' + os.path.join(sandbox_scripts, "uninstall.ps1") + '"'
                        ),
                    ),
                ]
            )
            self.assertEqual(_ps(setup_script).returncode, 0)

            args = [
                "-Base",
                sandbox_scripts,
                "-StatePath",
                state_path,
                "-LauncherShortcutName",
                self._unique_launcher_name(),
                "-StartMenuDir",
                os.path.join(tmp, "startmenu-never-created"),
                "-IfeoRootPath",
                "HKCU:\\Software\\BlitzNoAdsTestIfeo" + uuid.uuid4().hex,
                "-BlitzInstallDir",
                os.path.join(tmp, "Blitz"),
                "-UninstallKeyPath",
                key,
            ]

            # Keep a copy outside the tree for the rerun check below.
            rerun_dir = os.path.join(tmp, "rerun")
            os.makedirs(rerun_dir)
            shutil.copy2(UNINSTALL, os.path.join(rerun_dir, "uninstall.ps1"))
            shutil.copy2(
                os.path.join(SCRIPTS, "wiring_state.ps1"),
                os.path.join(rerun_dir, "wiring_state.ps1"),
            )

            try:
                dry = _ps_script(
                    os.path.join(sandbox_scripts, "uninstall.ps1"),
                    args + ["-DryRun"],
                )
                self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
                self.assertIn("would delete uninstall registry key", dry.stdout)
                self.assertIn("would schedule app tree removal", dry.stdout)
                self.assertTrue(os.path.isdir(sandbox))
                probe = _ps("Test-Path -LiteralPath %s" % _quote(key))
                self.assertIn("True", probe.stdout)

                real = _ps_script(
                    os.path.join(sandbox_scripts, "uninstall.ps1"), args
                )
                self.assertEqual(real.returncode, 0, real.stdout + real.stderr)
                self.assertIn("deleted uninstall registry key", real.stdout)

                probe = _ps("Test-Path -LiteralPath %s" % _quote(key))
                self.assertNotIn("True", probe.stdout)

                deadline = time.time() + 15
                while time.time() < deadline and os.path.exists(sandbox):
                    time.sleep(0.25)
                self.assertFalse(
                    os.path.exists(sandbox),
                    "app tree still present after uninstall: %s" % real.stdout,
                )

                rerun = _ps_script(os.path.join(rerun_dir, "uninstall.ps1"), args)
                self.assertEqual(rerun.returncode, 0, rerun.stdout + rerun.stderr)
                self.assertIn("nothing to restore", rerun.stdout.lower())
            finally:
                _ps(
                    "Remove-Item -LiteralPath %s -Recurse -Force "
                    "-ErrorAction SilentlyContinue" % _quote(key)
                )


if __name__ == "__main__":
    unittest.main()
