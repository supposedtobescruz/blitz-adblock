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
    return subprocess.run(args, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)


def _ps(command, timeout=180):
    return _run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command],
        timeout=timeout,
    )


def _ps_script(path, extra_args, timeout=180):
    # Product scripts are spawned with RemoteSigned since #60; run the same way
    # here so unsigned local extraction is covered end to end.
    return _run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", path]
        + list(extra_args),
        timeout=timeout,
    )


def _shortcut_arguments(lnk):
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut(%s); "
        "Write-Output $s.Arguments" % _ps_quote(lnk)
    )
    proc = _ps(script)
    if proc.returncode != 0:
        raise AssertionError(proc.stdout + proc.stderr)
    return proc.stdout.strip()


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


def _make_payload_app(tmp):
    """Minimal app payload layout (scripts/data/domains/wrapper) for install tests."""
    app = os.path.join(tmp, "app")
    shutil.copytree(SCRIPTS, os.path.join(app, "scripts"))
    data_dir = os.path.join(app, "data")
    os.makedirs(data_dir)
    shutil.copy2(
        os.path.join(ROOT, "data", "public_suffix_list.dat"),
        os.path.join(data_dir, "public_suffix_list.dat"),
    )
    shutil.copy2(os.path.join(ROOT, "domains.txt"), os.path.join(app, "domains.txt"))
    wrapper_dir = os.path.join(app, "wrapper")
    os.makedirs(wrapper_dir)
    with open(os.path.join(wrapper_dir, "BlitzNoAdsWrapper.exe"), "wb") as fh:
        fh.write(b"stub wrapper")
    return app


def _debugger_value(key_path):
    proc = _ps(
        "[string](Get-ItemProperty -LiteralPath %s -Name Debugger "
        "-ErrorAction SilentlyContinue).Debugger" % _ps_quote(key_path)
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stdout + proc.stderr)
    return proc.stdout.strip()


def _is_current_principal_admin():
    if not POWERSHELL:
        return False
    proc = _ps(
        "$p = New-Object Security.Principal.WindowsPrincipal("
        "[Security.Principal.WindowsIdentity]::GetCurrent()); "
        "Write-Output $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)"
    )
    return proc.returncode == 0 and proc.stdout.strip().lower() == "true"


class InstallScriptPolicyTests(unittest.TestCase):
    def test_install_script_has_no_executionpolicy_bypass(self):
        with open(INSTALL, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("-ExecutionPolicy Bypass", text)
        self.assertIn("-ExecutionPolicy RemoteSigned", text)

    def test_uninstall_whatif_never_elevates_with_fake_ifeo(self):
        # Issue #67: a BlitzNoAds IFEO value under a fake HKCU root must not
        # trigger the elevation relaunch on the -WhatIf (dry-run) path; the
        # run completes as a dry run and the fake value survives untouched.
        if not POWERSHELL:
            self.skipTest("PowerShell is required")
        with tempfile.TemporaryDirectory() as tmp:
            base_key = "HKCU:\\Software\\BlitzNoAdsTest" + uuid.uuid4().hex
            parent = base_key + "\\IFEO"
            key_path = parent + "\\Blitz.exe"
            wrapper = '"C:\\fake\\BlitzNoAdsWrapper.exe"'
            created = _ps(
                "New-Item -Path %s -Force | Out-Null; "
                "Set-ItemProperty -Path %s -Name Debugger -Value %s"
                % (_ps_quote(key_path), _ps_quote(key_path), _ps_quote(wrapper))
            )
            self.assertEqual(created.returncode, 0, created.stderr)
            try:
                proc = _ps_script(
                    UNINSTALL,
                    [
                        "-Base", SCRIPTS,
                        "-StatePath", os.path.join(tmp, "missing-state.json"),
                        "-LauncherShortcutName", "BlitzNoAdsTest-" + uuid.uuid4().hex,
                        "-StartMenuDir", os.path.join(tmp, "startmenu-never-created"),
                        "-IfeoRootPath", parent,
                        "-BlitzInstallDir", os.path.join(tmp, "Blitz"),
                        "-UninstallKeyPath", base_key + "Uninstall",
                        "-WhatIf",
                    ],
                    timeout=120,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("would delete IFEO Debugger value", proc.stdout)
                self.assertEqual(_debugger_value(key_path), wrapper)
            finally:
                _remove_key(base_key)

    def test_uninstall_relaunches_elevated_when_ifeo_present(self):
        # Issue #67: unelevated with a BlitzNoAds IFEO value present, the
        # script relaunches via Start-Process -Verb RunAs with the
        # -ElevatedRelaunch marker and exits with the child code (the exit
        # propagation itself is pinned by source contract; an in-session
        # mock cannot propagate a nonzero code through the -Command host),
        # without side effects in the parent. Start-Process is mocked
        # in-session so no real UAC prompt can appear.
        if not POWERSHELL:
            self.skipTest("PowerShell is required")
        if _is_current_principal_admin():
            self.skipTest("relaunch path requires an unelevated principal")
        with tempfile.TemporaryDirectory() as tmp:
            base_key = "HKCU:\\Software\\BlitzNoAdsTest" + uuid.uuid4().hex
            parent = base_key + "\\IFEO"
            key_path = parent + "\\Blitz.exe"
            wrapper = '"C:\\fake\\BlitzNoAdsWrapper.exe"'
            created = _ps(
                "New-Item -Path %s -Force | Out-Null; "
                "Set-ItemProperty -Path %s -Name Debugger -Value %s"
                % (_ps_quote(key_path), _ps_quote(key_path), _ps_quote(wrapper))
            )
            self.assertEqual(created.returncode, 0, created.stderr)
            marker = os.path.join(tmp, "relaunch-marker.txt")
            command = "\n".join(
                [
                    "function Start-Process {",
                    "    [CmdletBinding()] param([string]$FilePath, [string]$Verb, [string]$ArgumentList, [switch]$Wait, [switch]$PassThru, [string]$WindowStyle)",
                    "    [IO.File]::WriteAllText(%s, ($Verb + '|' + $FilePath + '|' + $ArgumentList))" % _ps_quote(marker),
                    "    return [pscustomobject]@{ ExitCode = 0 }",
                    "}",
                    "& %s -Base %s -StatePath %s -LauncherShortcutName %s -StartMenuDir %s -IfeoRootPath %s -BlitzInstallDir %s -UninstallKeyPath %s -SkipAppTreeRemoval"
                    % (
                        _ps_quote(UNINSTALL),
                        _ps_quote(SCRIPTS),
                        _ps_quote(os.path.join(tmp, "missing-state.json")),
                        _ps_quote("BlitzNoAdsTest-" + uuid.uuid4().hex),
                        _ps_quote(os.path.join(tmp, "startmenu-never-created")),
                        _ps_quote(parent),
                        _ps_quote(os.path.join(tmp, "Blitz")),
                        _ps_quote(base_key + "Uninstall"),
                    ),
                ]
            )
            try:
                proc = _ps(command, timeout=120)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("elevated uninstall exited with code 0", proc.stdout)
                self.assertTrue(os.path.isfile(marker), proc.stdout + proc.stderr)
                with open(marker, encoding="utf-8") as fh:
                    recorded = fh.read()
                self.assertIn("RunAs", recorded)
                self.assertIn("uninstall.ps1", recorded)
                self.assertIn("-ElevatedRelaunch", recorded)
                self.assertEqual(_debugger_value(key_path), wrapper)
            finally:
                _remove_key(base_key)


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
            version_file = os.path.join(tmp, "version.txt")
            os.makedirs(build_dir)
            with open(os.path.join(build_dir, "blitz-pac-url.txt"), "w", encoding="ascii") as fh:
                fh.write("STALE")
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
                        "-VersionFilePath",
                        version_file,
                    ],
                    timeout=180,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("done", proc.stdout.lower())

                # PAC generated into the overridden build directory.
                pac_url = os.path.join(build_dir, "blitz-pac-url.txt")
                self.assertTrue(os.path.isfile(pac_url), "PAC URL file missing")
                with open(pac_url, encoding="ascii") as fh:
                    pac_content = fh.read().strip()
                    self.assertGreater(len(pac_content), 0)
                    self.assertNotEqual(pac_content, "STALE")
                    self.assertTrue(pac_content.startswith("data:"))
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

                # The Start Menu folder gets the three expected shortcuts, and
                # every installer-created command line uses RemoteSigned (#60).
                for name in START_MENU_NAMES:
                    lnk_path = os.path.join(start_menu_dir, name)
                    self.assertTrue(
                        os.path.isfile(lnk_path),
                        "missing Start Menu shortcut: %s" % name,
                    )
                    arguments = _shortcut_arguments(lnk_path)
                    self.assertIn("RemoteSigned", arguments, name)
                    self.assertNotIn("Bypass", arguments, name)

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
                self.assertTrue(os.path.isfile(version_file), "version file missing")
                with open(version_file, encoding="utf-8-sig") as fh:
                    self.assertEqual(fh.read().strip(), _project_version())
                self.assertIn("uninstall.ps1", values["UninstallString"])
                self.assertIn("RemoteSigned", values["UninstallString"])
                self.assertNotIn("Bypass", values["UninstallString"])

                # Step results for Setup: every key present, worked steps ok.
                result_path = os.path.join(build_dir, "install-result.json")
                self.assertTrue(os.path.isfile(result_path), "install-result.json missing")
                with open(result_path, encoding="utf-8") as fh:
                    result = json.load(fh)
                self.assertEqual(
                    set(result),
                    {"pac", "shortcuts", "ifeo", "uninstallRegistration", "retarget"},
                )
                self.assertEqual(result["pac"], "ok")
                self.assertEqual(result["retarget"], "ok")
                self.assertEqual(result["uninstallRegistration"], "ok")
            finally:
                _remove_key(key)

    def test_install_whatif(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_payload_app(tmp)
            base = os.path.join(app, "scripts")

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
            version_file = os.path.join(tmp, "version.txt")
            key = "HKCU:\\Software\\BlitzNoAdsTest" + uuid.uuid4().hex
            base_key = key + "IFEO"
            ifeo_parent = base_key + "\\IFEO"
            ifeo_key_path = ifeo_parent + "\\Blitz.exe"

            try:
                proc = _ps_script(
                    INSTALL,
                    [
                        "-Base",
                        base,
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
                        "-VersionFilePath",
                        version_file,
                        "-IfeoRootPath",
                        ifeo_parent,
                        "-BlitzInstallDir",
                        fake_blitz_dir,
                        "-WhatIf",
                    ],
                    timeout=180,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

                # Every mutating step logged its would-do line instead of
                # running, including retarget_shortcuts.ps1's own DryRun
                # "would retarget:" output.
                self.assertIn("would generate PAC", proc.stdout)
                self.assertIn("would retarget:", proc.stdout)
                self.assertIn("would create desktop shortcut", proc.stdout)
                self.assertIn("would create Start Menu folder", proc.stdout)
                for name in START_MENU_NAMES:
                    self.assertIn("would create Start Menu shortcut", proc.stdout)
                    self.assertIn(name, proc.stdout)
                self.assertIn("would register uninstall entry", proc.stdout)
                self.assertIn(key, proc.stdout)
                self.assertIn("would write version file", proc.stdout)
                self.assertIn(version_file, proc.stdout)
                self.assertIn("would register IFEO", proc.stdout)
                self.assertIn(ifeo_key_path, proc.stdout)
                self.assertIn(
                    "install WhatIf complete: no changes were made", proc.stdout
                )

                # Nothing was actually written anywhere.
                self.assertFalse(
                    os.path.exists(os.path.join(desktop_dir, "Blitz (no ads).lnk")),
                    "desktop shortcut created despite -WhatIf",
                )
                self.assertFalse(
                    os.path.exists(start_menu_dir),
                    "Start Menu folder created despite -WhatIf",
                )
                self.assertFalse(
                    os.path.exists(version_file),
                    "version file written despite -WhatIf",
                )
                self.assertFalse(
                    os.path.exists(state_path),
                    "wiring state written despite -WhatIf",
                )
                self.assertFalse(
                    os.path.exists(os.path.join(build_dir, "blitz-pac-url.txt")),
                    "PAC generated despite -WhatIf",
                )
                self.assertFalse(
                    os.path.exists(
                        os.path.join(app, "wrapper", "wrapper.config.json")
                    ),
                    "IFEO wrapper config written despite -WhatIf",
                )
                self.assertEqual(_debugger_value(ifeo_key_path), "")

                probe = _ps(
                    "Get-ItemProperty -Path %s -ErrorAction Stop | Out-Null"
                    % _ps_quote(key)
                )
                self.assertNotEqual(
                    probe.returncode,
                    0,
                    "uninstall registry key created despite -WhatIf",
                )

                # The existing shortcut still points at the real Blitz.exe.
                target = _ps(
                    "$s = (New-Object -ComObject WScript.Shell).CreateShortcut(%s); "
                    "$s.TargetPath" % _ps_quote(lnk)
                )
                self.assertEqual(target.returncode, 0, target.stderr)
                self.assertEqual(_canonical(target.stdout.strip()), _canonical(fake_exe))
            finally:
                _remove_key(key)
                _remove_key(base_key)

    def test_skip_desktop_and_start_menu_shortcuts(self):
        with tempfile.TemporaryDirectory() as tmp:
            build_dir = os.path.join(tmp, "build")
            desktop_dir = os.path.join(tmp, "desktop")
            os.makedirs(desktop_dir)
            start_menu_dir = os.path.join(tmp, "startmenu", "BlitzNoAds")
            shortcut_dir = os.path.join(tmp, "shortcuts")
            os.makedirs(shortcut_dir)
            state_path = os.path.join(tmp, "wiring-state.json")
            version_file = os.path.join(tmp, "version.txt")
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
                        "-VersionFilePath",
                        version_file,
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

    def test_ifeo_registration_config_and_foreign_debugger(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_payload_app(tmp)
            base = os.path.join(app, "scripts")
            build_dir = os.path.join(tmp, "build")
            blitz_dir = os.path.join(tmp, "Blitz")
            os.makedirs(blitz_dir)
            with open(os.path.join(blitz_dir, "Blitz.exe"), "wb"):
                pass
            start_menu_dir = os.path.join(tmp, "startmenu", "BlitzNoAds")
            version_file = os.path.join(tmp, "version.txt")
            base_key = "HKCU:\\Software\\BlitzNoAdsTest" + uuid.uuid4().hex
            parent = base_key + "\\IFEO"
            key_path = parent + "\\Blitz.exe"
            wrapper_exe = os.path.join(app, "wrapper", "BlitzNoAdsWrapper.exe")

            install_args = [
                "-Base",
                base,
                "-BuildDir",
                build_dir,
                "-SkipShortcuts",
                "-SkipAutostart",
                        "-VersionFilePath",
                        version_file,
                "-SkipUninstallRegister",
                "-IfeoRootPath",
                parent,
                "-BlitzInstallDir",
                blitz_dir,
            ]

            try:
                proc = _ps_script(INSTALL, install_args, timeout=180)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

                self.assertEqual(_debugger_value(key_path), '"' + wrapper_exe + '"')
                self.assertIn("IFEO registered", proc.stdout)

                config_path = os.path.join(app, "wrapper", "wrapper.config.json")
                self.assertTrue(os.path.isfile(config_path), "wrapper config missing")
                with open(config_path, encoding="utf-8") as fh:
                    config = json.load(fh)
                self.assertEqual(config["TargetExeName"], "Blitz.exe")
                self.assertEqual(config["RealExeName"], "BlitzReal.exe")
                self.assertEqual(_canonical(config["InstallDir"]), _canonical(blitz_dir))
                self.assertEqual(
                    _canonical(config["PacUrlFile"]),
                    _canonical(os.path.join(build_dir, "blitz-pac-url.txt")),
                )

                # Uninstall removes only a BlitzNoAds-owned Debugger value.
                # -SkipAppTreeRemoval + throwaway uninstall key keep this
                # payload app (reused below) and the real registration intact.
                uninstall = _ps_script(
                    UNINSTALL,
                    [
                        "-Base",
                        base,
                        "-StatePath",
                        os.path.join(tmp, "missing-state.json"),
                        "-StartMenuDir",
                        start_menu_dir,
                        "-LauncherShortcutName",
                        "BlitzNoAdsTest-" + uuid.uuid4().hex,
                        "-IfeoRootPath",
                        parent,
                        "-BlitzInstallDir",
                        blitz_dir,
                        "-UninstallKeyPath",
                        base_key + "Uninstall",
                        "-SkipAppTreeRemoval",
                        # The fake HKCU IFEO value is BlitzNoAds-owned, so an
                        # unelevated run would take the elevation relaunch;
                        # the marker simulates the already-elevated child.
                        "-ElevatedRelaunch",
                    ],
                    timeout=120,
                )
                self.assertEqual(uninstall.returncode, 0, uninstall.stdout + uninstall.stderr)
                self.assertEqual(_debugger_value(key_path), "")

                # A Debugger value owned by another tool is never overwritten.
                foreign = "C:\\tools\\dbg.exe"
                created = _ps(
                    "New-Item -Path %s -Force | Out-Null; "
                    "Set-ItemProperty -Path %s -Name Debugger -Value %s"
                    % (_ps_quote(key_path), _ps_quote(key_path), _ps_quote(foreign))
                )
                self.assertEqual(created.returncode, 0, created.stderr)
                second = _ps_script(INSTALL, install_args, timeout=180)
                self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
                self.assertEqual(_debugger_value(key_path), foreign)
                self.assertIn("another tool", second.stdout)
            finally:
                _remove_key(base_key)

    def test_saved_preferences_are_honored(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_payload_app(tmp)
            base = os.path.join(app, "scripts")
            build_dir = os.path.join(tmp, "build")
            desktop_dir = os.path.join(tmp, "desktop")
            os.makedirs(desktop_dir)
            start_menu_dir = os.path.join(tmp, "startmenu", "BlitzNoAds")
            blitz_dir = os.path.join(tmp, "Blitz")
            os.makedirs(blitz_dir)
            with open(os.path.join(blitz_dir, "Blitz.exe"), "wb"):
                pass
            with open(os.path.join(app, ".installer-prefs.json"), "w", encoding="utf-8") as fh:
                fh.write('{"desktopShortcut": false, "keepBlockingAfterUpdates": false}')
            key = "HKCU:\\Software\\BlitzNoAdsTest" + uuid.uuid4().hex
            try:
                proc = _ps_script(
                    INSTALL,
                    [
                        "-Base", base,
                        "-BuildDir", build_dir,
                        "-ShortcutDirs", os.path.join(tmp, "shortcuts"),
                        "-StatePath", os.path.join(tmp, "wiring-state.json"),
                        "-DesktopDir", desktop_dir,
                        "-StartMenuDir", start_menu_dir,
                        "-UninstallKeyPath", key,
                        "-SkipAutostart",
                        "-VersionFilePath", os.path.join(tmp, "version.txt"),
                        "-BlitzInstallDir", blitz_dir,
                    ],
                    timeout=180,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("saved preference", proc.stdout)
                self.assertFalse(os.path.exists(os.path.join(desktop_dir, "Blitz (no ads).lnk")))
                self.assertIn("skipped (saved preference)", proc.stdout)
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
                    "-IfeoRootPath",
                    os.path.join(tmp, "ifeo-sim"),
                    "-UninstallKeyPath",
                    "HKCU:\\Software\\BlitzNoAdsTest" + uuid.uuid4().hex,
                    "-SkipAppTreeRemoval",
                ],
                timeout=120,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertFalse(
                os.path.exists(start_menu_dir),
                "Start Menu folder was not removed: %s" % proc.stdout,
            )

    def test_missing_blitz_skips_ifeo_and_reports_skipped(self):
        # No Blitz.exe at the resolved dir: wrapper config + IFEO are skipped
        # with a clear warning, the install still succeeds, and the result
        # file records ifeo as skipped (never ok).
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_payload_app(tmp)
            base = os.path.join(app, "scripts")
            build_dir = os.path.join(tmp, "build")
            blitz_dir = os.path.join(tmp, "BlitzMissing")
            os.makedirs(blitz_dir)
            base_key = "HKCU:\\Software\\BlitzNoAdsTest" + uuid.uuid4().hex
            parent = base_key + "\\IFEO"
            key_path = parent + "\\Blitz.exe"

            try:
                proc = _ps_script(
                    INSTALL,
                    [
                        "-Base",
                        base,
                        "-BuildDir",
                        build_dir,
                        "-SkipShortcuts",
                        "-SkipAutostart",
                        "-VersionFilePath",
                        os.path.join(tmp, "version.txt"),
                        "-SkipUninstallRegister",
                        "-IfeoRootPath",
                        parent,
                        "-BlitzInstallDir",
                        blitz_dir,
                    ],
                    timeout=180,
                )
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("Blitz not found at", proc.stdout)
                self.assertIn("update protection skipped", proc.stdout)
                self.assertIn("rerun Setup after installing Blitz", proc.stdout)
                self.assertFalse(
                    os.path.exists(os.path.join(app, "wrapper", "wrapper.config.json")),
                    "wrapper config written despite missing Blitz",
                )
                self.assertEqual(_debugger_value(key_path), "")
                with open(
                    os.path.join(build_dir, "install-result.json"), encoding="utf-8"
                ) as fh:
                    result = json.load(fh)
                self.assertEqual(result["ifeo"], "skipped")
                self.assertEqual(result["shortcuts"], "skipped")
                self.assertEqual(result["retarget"], "skipped")
            finally:
                _remove_key(base_key)


if __name__ == "__main__":
    unittest.main()
