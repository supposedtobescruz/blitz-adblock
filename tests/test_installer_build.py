"""Build and smoke-test the self-elevating installer without the manifest.

The exe is built with -NoManifest so -dangerously skipping UAC is not needed;
--dry-run verifies the embedded payload without extracting or running anything.
Skipped when the in-box .NET Framework csc.exe is unavailable.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
import uuid
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD_SCRIPT = os.path.join(ROOT, "scripts", "build_installer.ps1")

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
CSC_CANDIDATES = [
    r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
    r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe",
]
CSC = next((path for path in CSC_CANDIDATES if os.path.exists(path)), None)


def _run(args, timeout=240, cwd=None, stdin=None, env=None):
    return subprocess.run(
        args, capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, cwd=cwd, stdin=stdin, env=env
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


if __name__ == "__main__":
    unittest.main()
