"""Hermetic test for scripts/install.ps1.

The script is run against temporary BuildDir/DesktopDir/shortcut directories,
a temporary wiring-state path and a throwaway HKCU uninstall key. The real
Desktop, Start Menu, Run key and the production uninstall entry are never
touched. The autostart scan is disabled with -SkipAutostart for the same reason.

Python is optional here: when no Python exists the PowerShell PAC fallback is
exercised instead.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
INSTALL = os.path.join(SCRIPTS, "install.ps1")
UNINSTALL = os.path.join(SCRIPTS, "uninstall.ps1")

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")

START_MENU_NAMES = (
    "Blitz (no ads).lnk",
    "Uninstall BlitzNoAds.lnk",
    "BlitzNoAds Diagnose.lnk",
)


def _run(args, timeout=180):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def _ps(command, timeout=180):
    return _run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        timeout=timeout,
    )


def _ps_script(path, extra_args, timeout=180):
    return _run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", path]
        + list(extra_args),
        timeout=timeout,
    )


def _ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def _com_available():
    if not POWERSHELL:
        return False
    try:
        proc = _ps(
            "New-Object -ComObject WScript.Shell | Out-Null; Write-Output OK",
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and "OK" in proc.stdout


HAS_COM = _com_available()


def _canonical(path):
    return os.path.normcase(str(Path(path).resolve()))


def _project_version():
    with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as fh:
        match = re.search(r'(?m)^\s*version\s*=\s*"([^"]+)"', fh.read())
    return match.group(1) if match else "0.0.0"


def _create_shortcut(lnk, target, arguments, working_directory):
    script = "\n".join(
        [
            "$shell = New-Object -ComObject WScript.Shell",
            "$shortcut = $shell.CreateShortcut(%s)" % _ps_quote(lnk),
            "$shortcut.TargetPath = %s" % _ps_quote(target),
            "$shortcut.Arguments = %s" % _ps_quote(arguments),
            "$shortcut.WorkingDirectory = %s" % _ps_quote(working_directory),
            "$shortcut.Description = 'original fake shortcut'",
            "$shortcut.Save()",
        ]
    )
    proc = _ps(script)
    if proc.returncode != 0:
        raise AssertionError(
            "shortcut creation failed: %s\n%s" % (proc.stdout, proc.stderr)
        )


def _remove_key(key):
    _ps("Remove-Item -LiteralPath %s -Recurse -Force -ErrorAction SilentlyContinue" % _ps_quote(key))


@unittest.skipUnless(HAS_COM, "PowerShell with WScript.Shell COM is required")
class InstallScriptTests(unittest.TestCase):
    def test_install_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_blitz_dir = os.path.join(tmp, "Blitz")
            os.makedirs(fake_blitz_dir)
            fake_exe = os.path.join(fake_blitz_dir, "Blitz.exe")
            with open(fake_exe, "wb"):
                pass

            shortcut_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcut_dir)
            lnk = os.path.join(shortcut_dir, "Blitz.lnk")
            _create_shortcut(lnk, fake_exe, "--autostart", fake_blitz_dir)

            build_dir = os.path.join(tmp, "build")
            desktop_dir = os.path.join(tmp, "desktop")
            os.makedirs(desktop_dir)
            start_menu_dir = os.path.join(tmp, "startmenu", "BlitzNoAds")
            state_path = os.path.join(tmp, "wiring-state.json")
            key = "HKCU:\\Software\\BlitzNoAdsTest" + uuid.uuid4().hex

            try:
                proc = _ps_script(
                    INSTALL,
                    [
                        "-Base",
                        SCRIPTS,
                        "-BuildDir",
                        build_dir,
                        "-ShortcutDirs",
                        shortcut_dir,
                        "-StatePath",
                        state_path,
                        "-DesktopDir",
                        desktop_dir,
                        "-StartMenuDir",
                        start_menu_dir,
                        "-UninstallKeyPath",
                        key,
                        "-SkipAutostart",
                    ],
                    timeout=180,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("done", proc.stdout.lower())

                # PAC generated into the overridden build directory.
                pac_url = os.path.join(build_dir, "blitz-pac-url.txt")
                self.assertTrue(os.path.isfile(pac_url), "PAC URL file missing")
                with open(pac_url, encoding="ascii") as fh:
                    self.assertGreater(len(fh.read().strip()), 0)
                # python-path.txt proves the Python generator was used; the
                # make_pac.ps1 fallback leaves it absent.
                self.assertTrue(
                    os.path.exists(os.path.join(build_dir, "python-path.txt")),
                    "Python path cache missing; Python generation did not run",
                )

                # Wiring state records the original shortcut target.
                self.assertTrue(os.path.isfile(state_path))
                with open(state_path, encoding="utf-8-sig") as fh:
                    state = json.load(fh)
                shortcuts = state.get("shortcuts") or []
                if isinstance(shortcuts, dict):
                    shortcuts = [shortcuts]
                self.assertEqual(len(shortcuts), 1)
                self.assertEqual(_canonical(shortcuts[0]["path"]), _canonical(lnk))
                self.assertEqual(
                    _canonical(shortcuts[0]["targetPath"]), _canonical(fake_exe)
                )

                # The desktop launcher is created in the overridden directory.
                desktop_lnk = os.path.join(desktop_dir, "Blitz (no ads).lnk")
                self.assertTrue(os.path.isfile(desktop_lnk))

                # The Start Menu folder gets the three expected shortcuts.
                for name in START_MENU_NAMES:
                    self.assertTrue(
                        os.path.isfile(os.path.join(start_menu_dir, name)),
                        "missing Start Menu shortcut: %s" % name,
                    )

                # Uninstall entry exists with the expected values.
                read = _ps(
                    "$p = Get-ItemProperty -Path %s; "
                    "[pscustomobject]@{ DisplayName = $p.DisplayName; "
                    "DisplayVersion = $p.DisplayVersion; "
                    "UninstallString = $p.UninstallString } | ConvertTo-Json -Compress"
                    % _ps_quote(key)
                )
                self.assertEqual(read.returncode, 0, read.stderr)
                values = json.loads(read.stdout)
                self.assertEqual(values["DisplayName"], "Blitz NoAds")
                self.assertEqual(values["DisplayVersion"], _project_version())
                self.assertIn("uninstall.ps1", values["UninstallString"])
            finally:
                _remove_key(key)

    def test_skip_desktop_and_start_menu_shortcuts(self):
        with tempfile.TemporaryDirectory() as tmp:
            build_dir = os.path.join(tmp, "build")
            desktop_dir = os.path.join(tmp, "desktop")
            os.makedirs(desktop_dir)
            start_menu_dir = os.path.join(tmp, "startmenu", "BlitzNoAds")
            shortcut_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcut_dir)
            state_path = os.path.join(tmp, "wiring-state.json")
            key = "HKCU:\\Software\\BlitzNoAdsTest" + uuid.uuid4().hex

            try:
                proc = _ps_script(
                    INSTALL,
                    [
                        "-Base",
                        SCRIPTS,
                        "-BuildDir",
                        build_dir,
                        "-ShortcutDirs",
                        shortcut_dir,
                        "-StatePath",
                        state_path,
                        "-DesktopDir",
                        desktop_dir,
                        "-StartMenuDir",
                        start_menu_dir,
                        "-UninstallKeyPath",
                        key,
                        "-SkipAutostart",
                        "-SkipDesktopShortcut",
                        "-SkipStartMenuShortcuts",
                    ],
                    timeout=180,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

                self.assertFalse(
                    os.path.exists(os.path.join(desktop_dir, "Blitz (no ads).lnk")),
                    "desktop shortcut created despite -SkipDesktopShortcut",
                )
                for name in START_MENU_NAMES:
                    self.assertFalse(
                        os.path.exists(os.path.join(start_menu_dir, name)),
                        "Start Menu shortcut created despite -SkipStartMenuShortcuts: %s" % name,
                    )
            finally:
                _remove_key(key)

    def test_uninstall_removes_start_menu_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            start_menu_dir = os.path.join(tmp, "startmenu", "BlitzNoAds")
            os.makedirs(start_menu_dir)
            for name in START_MENU_NAMES:
                with open(os.path.join(start_menu_dir, name), "wb"):
                    pass

            # A nonexistent state file short-circuits the restore path; the
            # Start Menu cleanup still runs. The unique launcher name keeps the
            # real desktop shortcut untouched.
            proc = _ps_script(
                UNINSTALL,
                [
                    "-Base",
                    SCRIPTS,
                    "-StatePath",
                    os.path.join(tmp, "missing-wiring-state.json"),
                    "-StartMenuDir",
                    start_menu_dir,
                    "-LauncherShortcutName",
                    "BlitzNoAdsTest-" + uuid.uuid4().hex,
                ],
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertFalse(
                os.path.exists(start_menu_dir),
                "Start Menu folder was not removed: %s" % proc.stdout,
            )


if __name__ == "__main__":
    unittest.main()
