"""Build and smoke-test the self-elevating installer without the manifest.

The exe is built with -NoManifest so -dangerously skipping UAC is not needed;
--dry-run verifies the embedded payload without extracting or running anything.
Skipped when the in-box .NET Framework csc.exe is unavailable.
"""

from __future__ import annotations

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


def _run(args, timeout=240, cwd=None):
    return subprocess.run(
        args, capture_output=True, text=True, timeout=timeout, cwd=cwd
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

            payload = os.path.join(out_dir, "payload.zip")
            self.assertTrue(os.path.isfile(payload))
            names = _names(payload)
            for expected in (
                "scripts/install.ps1",
                "scripts/launch_noads.ps1",
                "data/public_suffix_list.dat",
                "domains.txt",
            ):
                self.assertIn(expected, names)

            dry = _run([exe, "--dry-run"], timeout=60)
            self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
            self.assertIn("installDir", dry.stdout)
            self.assertIn("BlitzNoAds", dry.stdout)
            self.assertIn("app", dry.stdout)
            self.assertIn("payload entries", dry.stdout)


if __name__ == "__main__":
    unittest.main()
