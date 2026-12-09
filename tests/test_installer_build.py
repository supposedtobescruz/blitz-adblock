"""Build and smoke-test the self-elevating installer without the manifest.

The exe is built with -NoManifest so -dangerously skipping UAC is not needed;
--dry-run verifies the embedded payload without extracting or running anything.
Skipped when the in-box .NET Framework csc.exe is unavailable.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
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


@unittest.skipUnless(CSC, "in-box .NET Framework csc.exe is required")
@unittest.skipUnless(POWERSHELL, "PowerShell is required")
class InstallerBuildTests(unittest.TestCase):
    def test_build_no_manifest_and_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = os.path.join(tmp, "installer")

            build = _run(
                [
                    POWERSHELL,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    BUILD_SCRIPT,
                    "-OutDir",
                    out_dir,
                    "-NoManifest",
                ],
                timeout=240,
            )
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
            env = dict(os.environ)
            env["BLITZ_NOADS_INSTALL_DIR"] = os.path.join(install_root, "BlitzNoAds", "app")
            silent = _run([exe, "--silent"], timeout=300, env=env, stdin=subprocess.DEVNULL)
            self.assertEqual(silent.returncode, 0, silent.stdout + silent.stderr)
            app_dir = os.path.join(install_root, "BlitzNoAds", "app")
            self.assertTrue(os.path.isfile(os.path.join(app_dir, "scripts", "install.ps1")))
            with open(os.path.join(app_dir, "version.txt"), encoding="utf-8-sig") as fh:
                self.assertEqual(fh.read().strip(), _project_version())
            parent = os.path.dirname(app_dir)
            leftovers = [n for n in os.listdir(parent) if n.startswith(".blitznoads-")]
            self.assertEqual(leftovers, [])
            silent2 = _run([exe, "--silent"], timeout=300, env=env, stdin=subprocess.DEVNULL)
            self.assertEqual(silent2.returncode, 0, silent2.stdout + silent2.stderr)


if __name__ == "__main__":
    unittest.main()
