"""Build and smoke-test the self-elevating installer without the manifest.

The exe is built with -NoManifest so -dangerously skipping UAC is not needed;
--dry-run verifies the embedded payload without extracting or running anything.
Skipped when the in-box .NET Framework csc.exe is unavailable.
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_SCRIPT = os.path.join(ROOT, "scripts", "build_installer.ps1")

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
CSC_CANDIDATES = [
    r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
    r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe",
]
CSC = next((path for path in CSC_CANDIDATES if os.path.exists(path)), None)


def _run(args, timeout=240, cwd=None, stdin=None, env=None, input=None):
    return subprocess.run(
        args,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=cwd,
        stdin=stdin,
        env=env,
        input=input,
    )


def _names(archive_path):
    with zipfile.ZipFile(archive_path) as archive:
        return [name.replace("\\", "/") for name in archive.namelist()]


def _project_version():
    with open(os.path.join(ROOT, "pyproject.toml"), encoding="utf-8") as fh:
        match = re.search(r'(?m)^\s*version\s*=\s*"([^"]+)"', fh.read())
    return match.group(1) if match else "0.0.0"


def _four_part_version(version):
    core = re.split(r"[-+]", version, maxsplit=1)[0].split(".")
    return ".".join(core + ["0"] * (4 - len(core)))


def _file_version_info(path):
    script = (
        "$i=[System.Diagnostics.FileVersionInfo]::GetVersionInfo('%s');"
        "[pscustomobject]@{FileVersion=$i.FileVersion;ProductVersion=$i.ProductVersion;"
        "CompanyName=$i.CompanyName;ProductName=$i.ProductName} | ConvertTo-Json -Compress"
    ) % path.replace("'", "''")
    result = _run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        timeout=60,
    )
    if result.returncode != 0:
        raise AssertionError(result.stdout + result.stderr)
    return json.loads(result.stdout.strip())


def _build(out_dir, *extra):
    return _run(
        [
            POWERSHELL,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            BUILD_SCRIPT,
            "-OutDir",
            out_dir,
        ]
        + list(extra),
        timeout=240,
    )


def _remove_test_keys(env):
    for name in ("BLITZ_NOADS_TEST_UNINSTALL_KEY_PATH", "BLITZ_NOADS_TEST_IFEO_ROOT_PATH"):
        key_path = env.get(name)
        if not key_path:
            continue
        _run(
            [
                POWERSHELL,
                "-NoProfile",
                "-Command",
                "Remove-Item -LiteralPath '%s' -Recurse -Force -ErrorAction SilentlyContinue"
                % key_path.replace("'", "''"),
            ],
            timeout=60,
        )


def _make_clean_env(tmp, install_root):
    """Hermetic env for BlitzNoAds-Clean.exe: no real Desktop/Start Menu/
    hardlink/registry/IFEO target is reachable from the child process."""
    desktop = os.path.join(tmp, "desktop")
    startmenu = os.path.join(tmp, "startmenu", "BlitzNoAds")
    shortcuts = os.path.join(tmp, "shortcuts")
    blitz_dir = os.path.join(tmp, "Blitz")
    for path in (desktop, startmenu, shortcuts, blitz_dir):
        os.makedirs(path)
    with open(os.path.join(blitz_dir, "Blitz.exe"), "wb"):
        pass
    token = uuid.uuid4().hex
    env = dict(os.environ)
    env["BLITZ_NOADS_INSTALL_DIR"] = os.path.join(install_root, "BlitzNoAds", "app")
    env["BLITZ_NOADS_TEST_DESKTOP_DIR"] = desktop
    env["BLITZ_NOADS_TEST_STARTMENU_DIR"] = startmenu
    env["BLITZ_NOADS_TEST_SHORTCUT_DIRS"] = shortcuts
    env["BLITZ_NOADS_TEST_UNINSTALL_KEY_PATH"] = "HKCU:\\Software\\BlitzNoAdsTest" + token
    env["BLITZ_NOADS_TEST_BLITZ_INSTALL_DIR"] = blitz_dir
    env["BLITZ_NOADS_TEST_SKIP_AUTOSTART"] = "1"
    env["BLITZ_NOADS_TEST_SKIP_IFEO"] = "1"
    env["BLITZ_NOADS_TEST_IFEO_ROOT_PATH"] = (
        "HKCU:\\Software\\BlitzNoAdsTest" + token + "IFEO"
    )
    # The spawned uninstall.ps1 reads the real Desktop for its launcher shortcut;
    # a GUID name makes that lookup miss without touching the real shortcut.
    env["BLITZ_NOADS_TEST_LAUNCHER_NAME"] = "BlitzNoAds-Clean-Test-" + token
    paths = {
        "desktop": desktop,
        "startmenu": startmenu,
        "blitz": blitz_dir,
    }
    return env, paths


def _prepare_installed_scripts(install_root, tamper_marker=None):
    app_dir = os.path.join(install_root, "BlitzNoAds", "app")
    scripts_dir = os.path.join(app_dir, "scripts")
    os.makedirs(scripts_dir)
    for name in ("uninstall.ps1", "wiring_state.ps1", "hosts_revert.ps1"):
        shutil.copy2(os.path.join(ROOT, "scripts", name), os.path.join(scripts_dir, name))
    if tamper_marker:
        with open(os.path.join(scripts_dir, "uninstall.ps1"), "a", encoding="utf-8") as fh:
            fh.write(
                "\nNew-Item -ItemType File -Force -Path '%s' | Out-Null\n"
                % tamper_marker.replace("'", "''")
            )
    return app_dir


@unittest.skipUnless(CSC, "in-box .NET Framework csc.exe is required")
@unittest.skipUnless(POWERSHELL, "PowerShell is required")
class InstallerBuildTests(unittest.TestCase):
    def test_build_no_manifest_and_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "installer")

            build = _build(out_dir, "-NoManifest")
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)

            exe = os.path.join(
                out_dir, "BlitzNoAds-Setup-%s.exe" % _project_version()
            )
            self.assertTrue(os.path.isfile(exe), build.stdout)
            self.assertGreater(os.path.getsize(exe), 50 * 1024)

            clean_exe = os.path.join(
                out_dir, "BlitzNoAds-Clean-%s.exe" % _project_version()
            )
            self.assertTrue(os.path.isfile(clean_exe), build.stdout)
            self.assertGreater(os.path.getsize(clean_exe), 30 * 1024)
            with open(clean_exe, "rb") as fh:
                clean_bytes = fh.read()
            for resource_name in (b"UninstallPs1", b"WiringStatePs1", b"HostsRevertPs1"):
                self.assertIn(resource_name, clean_bytes)

            wrapper_exe = os.path.join(out_dir, "wrapper", "BlitzNoAdsWrapper.exe")
            self.assertTrue(os.path.isfile(wrapper_exe), build.stdout)
            # All three exes carry the pyproject-derived 4-part FileVersion, the
            # informational version and the BlitzNoAds company identity.
            self._assert_exe_metadata(
                {
                    exe: "Blitz NoAds",
                    clean_exe: "Blitz No Ads Clean",
                    wrapper_exe: "Blitz No Ads Wrapper",
                }
            )

            payload = os.path.join(out_dir, "payload.zip")
            self.assertTrue(os.path.isfile(payload))
            names = _names(payload)
            for expected in (
                "scripts/install.ps1",
                "scripts/launch_noads.ps1",
                "data/public_suffix_list.dat",
                "wrapper/BlitzNoAdsWrapper.exe",
                "domains.txt",
            ):
                self.assertIn(expected, names)
            self.assertIn("version.txt", names)
            self.assertIn("SHA256SUMS.txt", names)
            with zipfile.ZipFile(payload) as archive:
                self.assertEqual(
                    archive.read("version.txt").decode("utf-8").strip(),
                    _project_version(),
                )
                actual_by_normalized = {
                    name.replace("\\", "/"): name for name in archive.namelist()
                }
                manifest_text = archive.read(actual_by_normalized["SHA256SUMS.txt"]).decode(
                    "utf-8"
                )
                listed = {}
                for line in manifest_text.splitlines():
                    if not line.strip():
                        continue
                    expected_hash, listed_path = line.split("  ", 1)
                    listed_path = listed_path.replace("\\", "/")
                    listed[listed_path] = expected_hash.strip()
                self.assertNotIn("SHA256SUMS.txt", listed)
                self.assertGreater(len(listed), 0)
                for listed_path, expected_hash in listed.items():
                    self.assertIn(listed_path, actual_by_normalized)
                    entry_bytes = archive.read(actual_by_normalized[listed_path])
                    self.assertEqual(
                        hashlib.sha256(entry_bytes).hexdigest().lower(),
                        expected_hash.lower(),
                        listed_path,
                    )

            dry = _run([exe, "--dry-run"], timeout=60)
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertIn("installDir", dry.stdout)
            self.assertIn("BlitzNoAds", dry.stdout)
            self.assertIn("app", dry.stdout)
            self.assertIn("payload entries", dry.stdout)
            self.assertIn("payload version: " + _project_version(), dry.stdout)
            self.assertIn("payload integrity: OK", dry.stdout)

            # --silent must skip every prompt; with --dry-run it returns at once.
            silent_dry = _run(
                [exe, "--silent", "--dry-run"],
                timeout=60,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(silent_dry.returncode, 0, silent_dry.stdout + silent_dry.stderr)
            self.assertIn("dry run", silent_dry.stdout)

            clean_dry = _run(
                [clean_exe, "--dry-run"],
                timeout=30,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(clean_dry.returncode, 0, clean_dry.stdout + clean_dry.stderr)
            self.assertIn("BlitzNoAds", clean_dry.stdout)
            self.assertIn("app dir", clean_dry.stdout)
            self.assertIn("IFEO", clean_dry.stdout)
            self.assertIn("embedded uninstall", clean_dry.stdout)
            self.assertIn("embedded uninstall: available", clean_dry.stdout)

            clean_silent_dry = _run(
                [clean_exe, "--silent", "--dry-run"],
                timeout=30,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(
                clean_silent_dry.returncode, 0,
                clean_silent_dry.stdout + clean_silent_dry.stderr,
            )

            # Silent install into a redirected LOCALAPPDATA (stage-swap path),
            # then a second silent run over the existing dir (upgrade path).
            install_root = os.path.join(tmp, "localappdata")
            os.makedirs(install_root)
            # Hermetic redirection for every install.ps1 mutating step:
            # without these, --silent writes REAL Desktop/Start Menu
            # shortcuts, retargets the real Run key, registers the real
            # uninstall key, and points HKLM IFEO at the temp wrapper
            # (deleted at test end, breaking later real launches).
            test_desktop = os.path.join(tmp, "desktop")
            test_startmenu = os.path.join(tmp, "startmenu", "BlitzNoAds")
            test_shortcuts = os.path.join(tmp, "shortcuts")
            test_blitz_dir = os.path.join(tmp, "Blitz")
            for path in (test_desktop, test_startmenu, test_shortcuts, test_blitz_dir):
                os.makedirs(path)
            with open(os.path.join(test_blitz_dir, "Blitz.exe"), "wb"):
                pass
            test_key = "HKCU:\\Software\\BlitzNoAdsTest" + uuid.uuid4().hex
            env = dict(os.environ)
            env["BLITZ_NOADS_INSTALL_DIR"] = os.path.join(install_root, "BlitzNoAds", "app")
            env["BLITZ_NOADS_TEST_DESKTOP_DIR"] = test_desktop
            env["BLITZ_NOADS_TEST_STARTMENU_DIR"] = test_startmenu
            env["BLITZ_NOADS_TEST_SHORTCUT_DIRS"] = test_shortcuts
            env["BLITZ_NOADS_TEST_UNINSTALL_KEY_PATH"] = test_key
            env["BLITZ_NOADS_TEST_BLITZ_INSTALL_DIR"] = test_blitz_dir
            env["BLITZ_NOADS_TEST_SKIP_AUTOSTART"] = "1"
            env["BLITZ_NOADS_TEST_SKIP_IFEO"] = "1"
            silent = _run([exe, "--silent"], timeout=300, env=env, stdin=subprocess.DEVNULL)
            self.assertEqual(silent.returncode, 0, silent.stdout + silent.stderr)
            app_dir = os.path.join(install_root, "BlitzNoAds", "app")
            self.assertTrue(os.path.isfile(os.path.join(app_dir, "scripts", "install.ps1")))
            with open(os.path.join(app_dir, "version.txt"), encoding="utf-8-sig") as fh:
                self.assertEqual(fh.read().strip(), _project_version())
            with open(
                os.path.join(app_dir, "build", "install-result.json"), encoding="utf-8"
            ) as fh:
                install_result = json.load(fh)
            self.assertEqual(install_result["pac"], "ok")
            self.assertEqual(install_result["ifeo"], "skipped")
            parent = os.path.dirname(app_dir)
            leftovers = [n for n in os.listdir(parent) if n.startswith(".blitznoads-")]
            self.assertEqual(leftovers, [])
            self.assertTrue(
                os.path.isfile(os.path.join(test_desktop, "Blitz (no ads).lnk")),
                "silent install must create the desktop shortcut in the redirected dir",
            )
            silent2 = _run([exe, "--silent"], timeout=300, env=env, stdin=subprocess.DEVNULL)
            self.assertEqual(silent2.returncode, 0, silent2.stdout + silent2.stderr)
            _run([POWERSHELL, "-NoProfile", "-Command", "Remove-Item -Recurse -Force -ErrorAction SilentlyContinue '" + test_key + "'"], timeout=60)

    def test_setup_rejects_tampered_extracted_script(self):
        # Issue #43: the console path prompts between extraction and the
        # elevated install.ps1 spawn. A script swapped in that window must not
        # run; Setup re-hashes the extracted scripts before spawning.
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "installer")
            build = _build(out_dir, "-NoManifest")
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            exe = os.path.join(out_dir, "BlitzNoAds-Setup-%s.exe" % _project_version())

            install_root = os.path.join(tmp, "localappdata")
            os.makedirs(install_root)
            env, paths = _make_clean_env(tmp, install_root)
            marker = os.path.join(tmp, "tampered-script-ran.txt")
            env["BLITZ_NOADS_TEST_TAMPER_SCRIPT"] = os.path.join("scripts", "install.ps1")
            env["BLITZ_NOADS_TEST_TAMPER_MARKER"] = marker
            try:
                run = _run(
                    [exe, "--silent"], timeout=300, env=env, stdin=subprocess.DEVNULL
                )
                output = run.stdout + run.stderr
                self.assertNotEqual(run.returncode, 0, output)
                self.assertIn("extracted script integrity check failed", output)
                self.assertFalse(
                    os.path.exists(marker),
                    "tampered install.ps1 was executed",
                )
                self.assertFalse(
                    os.path.isfile(os.path.join(paths["desktop"], "Blitz (no ads).lnk")),
                    "install.ps1 ran far enough to create shortcuts",
                )
                install_script = os.path.join(
                    install_root, "BlitzNoAds", "app", "scripts", "install.ps1"
                )
                with open(install_script, encoding="utf-8") as fh:
                    self.assertIn("# tampered", fh.read())
            finally:
                _remove_test_keys(env)

    def test_clean_prefers_verified_scripts_and_never_runs_tampered_copy(self):
        # Issue #43/#60: Clean must use hash-matching installed scripts, else
        # its embedded copies extracted under the app dir - never %TEMP% - and
        # never execute a tampered installed uninstall.ps1.
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "installer")
            build = _build(out_dir, "-NoManifest")
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            clean_exe = os.path.join(
                out_dir, "BlitzNoAds-Clean-%s.exe" % _project_version()
            )

            temp_prefix = os.path.join(tempfile.gettempdir(), "BlitzNoAds-Clean-*")
            temp_before = set(glob.glob(temp_prefix))

            install_root = os.path.join(tmp, "localappdata")
            os.makedirs(install_root)
            env, paths = _make_clean_env(tmp, install_root)
            blitz_dir = paths["blitz"]
            try:
                # (a) Untampered copies match the embedded hashes: Clean runs them.
                _prepare_installed_scripts(install_root)
                with open(os.path.join(blitz_dir, "BlitzReal.exe"), "wb"):
                    pass
                verified = _run(
                    [clean_exe, "--silent"],
                    timeout=180,
                    env=env,
                    stdin=subprocess.DEVNULL,
                )
                self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
                self.assertIn(
                    "using installed uninstall.ps1 (hash verified)", verified.stdout
                )
                self.assertFalse(
                    os.path.isdir(os.path.join(install_root, "BlitzNoAds", "app")),
                    "Clean did not remove the app tree",
                )

                # (b) Tampered installed copy: embedded scripts run instead and
                # the tampered file is never executed (no marker).
                marker = os.path.join(tmp, "tampered-uninstall-ran.txt")
                app_dir = _prepare_installed_scripts(install_root, tamper_marker=marker)
                with open(os.path.join(blitz_dir, "BlitzReal.exe"), "wb"):
                    pass
                tampered = _run(
                    [clean_exe, "--silent"],
                    timeout=180,
                    env=env,
                    stdin=subprocess.DEVNULL,
                )
                output = tampered.stdout + tampered.stderr
                self.assertEqual(tampered.returncode, 0, output)
                self.assertFalse(os.path.exists(marker), "tampered uninstall.ps1 ran")
                self.assertNotIn("using installed uninstall.ps1", tampered.stdout)
                self.assertIn(
                    "using embedded uninstall.ps1 (extracted to app dir):", tampered.stdout
                )
                line = [
                    item
                    for item in tampered.stdout.splitlines()
                    if "using embedded uninstall.ps1 (extracted to app dir):" in item
                ][0]
                embedded_path = line.split(": ", 1)[1].strip()
                # Clean prints the long (expanded) form of the path while
                # app_dir may carry the 8.3 short form (RUNNER~1); resolve
                # both sides before comparing prefixes.
                self.assertTrue(
                    os.path.normcase(str(Path(embedded_path).resolve())).startswith(
                        os.path.normcase(str(Path(app_dir).resolve())) + os.sep
                    ),
                    embedded_path,
                )
                self.assertFalse(
                    os.path.normcase(embedded_path).startswith(
                        os.path.normcase(
                            os.path.join(tempfile.gettempdir(), "BlitzNoAds-Clean-")
                        )
                    ),
                    "embedded scripts were extracted under %%TEMP%%: %s" % embedded_path,
                )
                self.assertFalse(os.path.exists(os.path.join(blitz_dir, "BlitzReal.exe")))
                self.assertFalse(
                    os.path.isdir(os.path.join(install_root, "BlitzNoAds", "app"))
                )

                self.assertEqual(set(glob.glob(temp_prefix)), temp_before)
            finally:
                _remove_test_keys(env)

    def _build_clean_exe(self, tmp):
        out_dir = os.path.join(tmp, "installer")
        build = _build(out_dir, "-NoManifest")
        self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
        return os.path.join(out_dir, "BlitzNoAds-Clean-%s.exe" % _project_version())

    def test_clean_no_gui_cancel_keeps_everything(self):
        # --no-gui keeps the console gate: an answer other than SIL cancels
        # with exit 0 and removes nothing.
        with tempfile.TemporaryDirectory() as tmp:
            clean_exe = self._build_clean_exe(tmp)
            install_root = os.path.join(tmp, "localappdata")
            os.makedirs(install_root)
            env, paths = _make_clean_env(tmp, install_root)
            env.pop("BLITZ_NOADS_CACHE_WIPE", None)
            try:
                app_dir = _prepare_installed_scripts(install_root)
                run = _run([clean_exe, "--no-gui"], timeout=120, env=env, input="no\n")
                output = run.stdout + run.stderr
                self.assertEqual(run.returncode, 0, output)
                self.assertIn("Type SIL to proceed: ", run.stdout)
                self.assertIn("cancelled", run.stdout)
                self.assertTrue(
                    os.path.isdir(app_dir),
                    "--no-gui cancel must leave the app tree intact",
                )
                self.assertTrue(
                    os.path.isfile(os.path.join(app_dir, "scripts", "uninstall.ps1"))
                )
            finally:
                _remove_test_keys(env)

    def test_clean_no_gui_sil_confirms_and_removes_app_tree(self):
        # --no-gui with SIL then "n" removes the app tree, skips the cache and
        # never touches the real %APPDATA%\Blitz cache path.
        with tempfile.TemporaryDirectory() as tmp:
            clean_exe = self._build_clean_exe(tmp)
            install_root = os.path.join(tmp, "localappdata")
            os.makedirs(install_root)
            env, paths = _make_clean_env(tmp, install_root)
            env.pop("BLITZ_NOADS_CACHE_WIPE", None)
            try:
                app_dir = _prepare_installed_scripts(install_root)
                run = _run(
                    [clean_exe, "--no-gui"], timeout=180, env=env, input="SIL\nn\n"
                )
                output = run.stdout + run.stderr
                self.assertEqual(run.returncode, 0, output)
                self.assertIn(
                    "Wipe Blitz cache (Cache, Code Cache, Service Worker)? [y/N]: ",
                    run.stdout,
                )
                self.assertIn("cache wipe not requested", run.stdout)
                self.assertNotIn("deleted cache dir", run.stdout)
                self.assertFalse(
                    os.path.isdir(os.path.join(install_root, "BlitzNoAds", "app")),
                    "confirmed --no-gui run must remove the app tree",
                )
                self.assertFalse(os.path.exists(app_dir))
            finally:
                _remove_test_keys(env)

    def test_clean_default_args_force_console_hook(self):
        # Pins the GUI decision fallback: the default (no args) invocation is
        # the GUI path on an interactive desktop, and BLITZ_NOADS_TEST_FORCE_CONSOLE=1
        # is the documented test hook that swaps in the console flow.
        with tempfile.TemporaryDirectory() as tmp:
            clean_exe = self._build_clean_exe(tmp)
            install_root = os.path.join(tmp, "localappdata")
            os.makedirs(install_root)
            env, paths = _make_clean_env(tmp, install_root)
            env.pop("BLITZ_NOADS_CACHE_WIPE", None)
            env["BLITZ_NOADS_TEST_FORCE_CONSOLE"] = "1"
            try:
                app_dir = _prepare_installed_scripts(install_root)
                run = _run([clean_exe], timeout=120, env=env, input="no\n")
                output = run.stdout + run.stderr
                self.assertEqual(run.returncode, 0, output)
                self.assertIn("Type SIL to proceed: ", run.stdout)
                self.assertIn("cancelled", run.stdout)
                self.assertTrue(os.path.isdir(app_dir))
            finally:
                _remove_test_keys(env)

    def test_clean_uninstall_failure_keeps_app_tree_and_state(self):
        # A corrupt wiring-state.json makes the hash-verified uninstall.ps1
        # exit nonzero. Clean must record that as a failure, exit 1, and keep
        # the app tree + state file for a retry instead of deleting them.
        with tempfile.TemporaryDirectory() as tmp:
            clean_exe = self._build_clean_exe(tmp)
            install_root = os.path.join(tmp, "localappdata")
            os.makedirs(install_root)
            env, paths = _make_clean_env(tmp, install_root)
            env.pop("BLITZ_NOADS_CACHE_WIPE", None)
            try:
                app_dir = _prepare_installed_scripts(install_root)
                build_dir = os.path.join(app_dir, "build")
                os.makedirs(build_dir)
                state_path = os.path.join(build_dir, "wiring-state.json")
                with open(state_path, "w", encoding="utf-8") as fh:
                    fh.write("not json {")
                with open(os.path.join(paths["blitz"], "BlitzReal.exe"), "wb"):
                    pass
                run = _run(
                    [clean_exe, "--silent"],
                    timeout=180,
                    env=env,
                    stdin=subprocess.DEVNULL,
                )
                output = run.stdout + run.stderr
                self.assertEqual(run.returncode, 1, output)
                self.assertIn("uninstall.ps1", output)
                self.assertIn("summary: 1 failure", output)
                self.assertTrue(
                    os.path.isdir(app_dir),
                    "failed uninstall must keep the app tree",
                )
                self.assertTrue(
                    os.path.isfile(os.path.join(app_dir, "scripts", "uninstall.ps1"))
                )
                self.assertTrue(os.path.isfile(state_path), "wiring state deleted")
                with open(state_path, encoding="utf-8") as fh:
                    self.assertEqual(fh.read(), "not json {")
            finally:
                _remove_test_keys(env)

    def test_setup_failed_upgrade_restores_previous_tree(self):
        # Rollback: the backup of a previous install is deleted only after
        # install.ps1 succeeds. A tampered second run (hash check rejects the
        # scripts before spawn) must restore the previous tree untouched.
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "installer")
            build = _build(out_dir, "-NoManifest")
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            exe = os.path.join(out_dir, "BlitzNoAds-Setup-%s.exe" % _project_version())
            install_root = os.path.join(tmp, "localappdata")
            os.makedirs(install_root)
            env, paths = _make_clean_env(tmp, install_root)
            app_dir = os.path.join(install_root, "BlitzNoAds", "app")
            try:
                first = _run(
                    [exe, "--silent"], timeout=300, env=env, stdin=subprocess.DEVNULL
                )
                self.assertEqual(first.returncode, 0, first.stdout + first.stderr)

                tampered_env = dict(env)
                tampered_env["BLITZ_NOADS_TEST_TAMPER_SCRIPT"] = os.path.join(
                    "scripts", "install.ps1"
                )
                second = _run(
                    [exe, "--silent"],
                    timeout=300,
                    env=tampered_env,
                    stdin=subprocess.DEVNULL,
                )
                output = second.stdout + second.stderr
                self.assertNotEqual(second.returncode, 0, output)
                self.assertIn("extracted script integrity check failed", output)
                with open(
                    os.path.join(app_dir, "scripts", "install.ps1"), encoding="utf-8"
                ) as fh:
                    self.assertNotIn("# tampered", fh.read())
                with open(
                    os.path.join(app_dir, "version.txt"), encoding="utf-8-sig"
                ) as fh:
                    self.assertEqual(fh.read().strip(), _project_version())
                parent = os.path.dirname(app_dir)
                leftovers = [
                    n for n in os.listdir(parent) if n.startswith(".blitznoads-backup-")
                ]
                self.assertEqual(leftovers, [])
            finally:
                _remove_test_keys(env)

    def _assert_exe_metadata(self, expected_products):
        version = _project_version()
        four_part = _four_part_version(version)
        for path, product in expected_products.items():
            info = _file_version_info(path)
            name = os.path.basename(path)
            self.assertEqual(info["FileVersion"], four_part, name)
            self.assertEqual(info["ProductVersion"], version, name)
            self.assertEqual(info["CompanyName"], "BlitzNoAds", name)
            self.assertEqual(info["ProductName"], product, name)

    def test_manifest_identity_per_exe(self):
        version = _project_version()
        four_part = _four_part_version(version)
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "installer")
            build = _build(out_dir)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)

            generated = os.path.join(out_dir, "generated")
            entries = (
                (
                    "blitznoads-setup.manifest",
                    "BlitzNoAds-Setup-%s.exe" % version,
                    "BlitzNoAds.Setup",
                    "requireAdministrator",
                ),
                (
                    "blitznoads-clean.manifest",
                    "BlitzNoAds-Clean-%s.exe" % version,
                    "BlitzNoAds.Clean",
                    "requireAdministrator",
                ),
                (
                    "blitznoads-wrapper.manifest",
                    os.path.join("wrapper", "BlitzNoAdsWrapper.exe"),
                    "BlitzNoAds.Wrapper",
                    "asInvoker",
                ),
            )
            for manifest_name, exe_rel, identity, level in entries:
                with open(os.path.join(generated, manifest_name), encoding="utf-8") as fh:
                    text = fh.read()
                self.assertIn('name="%s"' % identity, text)
                self.assertIn('version="%s"' % four_part, text)
                self.assertIn('level="%s"' % level, text)
                self.assertNotIn("__ASSEMBLY", text)

                with open(os.path.join(out_dir, exe_rel), "rb") as fh:
                    exe_bytes = fh.read()
                self.assertIn(('name="%s"' % identity).encode("utf-8"), exe_bytes, exe_rel)
                self.assertIn(('level="%s"' % level).encode("utf-8"), exe_bytes, exe_rel)

            with open(
                os.path.join(out_dir, "wrapper", "BlitzNoAdsWrapper.exe"), "rb"
            ) as fh:
                self.assertNotIn(b"requireAdministrator", fh.read())

    def test_version_drift_fails_build(self):
        # The Setup.Version fallback constant and non-numeric versions must fail
        # the build loudly instead of shipping mismatched metadata.
        with tempfile.TemporaryDirectory() as tmp:
            drift = _build(
                os.path.join(tmp, "drift"), "-Version", "9.9.9", "-NoManifest"
            )
            drift_output = drift.stdout + drift.stderr
            self.assertNotEqual(drift.returncode, 0, drift_output)
            self.assertIn("Setup.Version", drift_output)

            numeric = _build(
                os.path.join(tmp, "numeric"), "-Version", "1.2.beta", "-NoManifest"
            )
            numeric_output = numeric.stdout + numeric.stderr
            self.assertNotEqual(numeric.returncode, 0, numeric_output)
            self.assertIn("Invalid version", numeric_output)


class InstallerSourceContractTests(unittest.TestCase):
    """Lightweight source contracts for GUI safety wiring that cannot be
    driven headlessly here (cancellation, single-instance, profile warning).
    The runtime paths are covered by the exe tests above."""

    def _read(self, rel):
        with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
            return fh.read()

    def test_single_instance_and_cancellation_contracts(self):
        setup = self._read(os.path.join("installer", "BlitzNoAdsSetup.cs"))
        clean = self._read(os.path.join("installer", "BlitzNoAdsClean.cs"))
        for text, name in ((setup, "Setup"), (clean, "Clean")):
            self.assertIn(r"Global\BlitzNoAds.Installer", text, name)
            self.assertIn("AbandonedMutexException", text, name)
            self.assertIn("WorkerSupportsCancellation = true", text, name)
            self.assertIn("CancelAsync()", text, name)
            self.assertIn("600000", text, name)  # 10 minute overall timeout
            self.assertIn("GetProfileMismatchWarning", text, name)
            self.assertIn("GetExplorerOwnerLeaf", text, name)
        self.assertIn('AccessibleName = "Installation log"', setup)
        self.assertIn('AccessibleName = "Cleanup log"', clean)
        self.assertIn('AccessibleName = "Installation progress"', setup)
        self.assertIn('AccessibleName = "Cleanup progress"', clean)
        self.assertIn("AcceptButton", setup)
        self.assertIn("AcceptButton", clean)
        # Dead 2-arg overload must stay gone; only the 3-arg spawn remains.
        self.assertNotIn(
            "RunUninstall(string scriptPath, string workingDirectory)\n",
            clean,
        )

    def test_setup_partial_success_contracts(self):
        setup = self._read(os.path.join("installer", "BlitzNoAdsSetup.cs"))
        self.assertIn("install-result.json", setup)
        self.assertIn("Installed with warnings", setup)
        self.assertIn("RollbackExtractedPayload", setup)
        self.assertIn("CommitExtractedPayload", setup)
        self.assertNotIn("including after Blitz updates.\r\n", setup)
        install = self._read(os.path.join("scripts", "install.ps1"))
        self.assertIn("Blitz not found at", install)
        self.assertIn("update protection skipped", install)
        self.assertIn("install-result.json", install)
        self.assertIn("Resolve-BlitzInstallDir", install)


if __name__ == "__main__":
    unittest.main()
