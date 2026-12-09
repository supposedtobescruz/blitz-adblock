"""Byte-for-byte parity between scripts/make_pac.py and scripts/make_pac.ps1."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY_SCRIPT = os.path.join(ROOT, "scripts", "make_pac.py")
PS_SCRIPT = os.path.join(ROOT, "scripts", "make_pac.ps1")
DOMAINS = os.path.join(ROOT, "domains.txt")

POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")

OUTPUTS = ("blitz.pac", "blitz-min.pac", "blitz-pac-url.txt")


def _digest(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
class MakePacParityTests(unittest.TestCase):
    def _assert_parity(self, domains: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            py_dir = os.path.join(tmp, "py")
            ps_dir = os.path.join(tmp, "ps")
            os.makedirs(py_dir)
            os.makedirs(ps_dir)
            py = subprocess.run(
                [sys.executable, PY_SCRIPT, "-d", domains, "-o", py_dir],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(py.returncode, 0, py.stderr)
            ps = subprocess.run(
                [
                    POWERSHELL,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    PS_SCRIPT,
                    "-Domains",
                    domains,
                    "-Out",
                    ps_dir,
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(ps.returncode, 0, ps.stderr)

            for name in OUTPUTS:
                with self.subTest(file=name):
                    self.assertEqual(
                        _digest(os.path.join(py_dir, name)),
                        _digest(os.path.join(ps_dir, name)),
                        "%s differs between make_pac.py and make_pac.ps1" % name,
                    )

    def test_repository_domain_list_parity(self):
        self._assert_parity(DOMAINS)

    def test_edge_case_domain_list_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            domains = os.path.join(tmp, "domains.txt")
            with open(domains, "w", encoding="utf-8") as fh:
                fh.write(
                    "# comment\n"
                    "\n"
                    "Example.COM.\n"
                    "example.com\n"
                    "c.bing.com\n"
                    "www.ck\n"
                    "a.www.ck\n"
                    "x.foo.ck\n"
                    "ad-server.example.co.uk\n"
                    "  Ads.Example.COM.  \n"
                )
            self._assert_parity(domains)

    def test_ip_literal_rejected_by_both(self):
        with tempfile.TemporaryDirectory() as tmp:
            domains = os.path.join(tmp, "domains.txt")
            with open(domains, "w", encoding="utf-8") as fh:
                fh.write("example.com\n127.0.0.1\n")
            py_dir = os.path.join(tmp, "py")
            ps_dir = os.path.join(tmp, "ps")
            os.makedirs(py_dir)
            os.makedirs(ps_dir)
            py = subprocess.run(
                [sys.executable, PY_SCRIPT, "-d", domains, "-o", py_dir],
                capture_output=True, text=True, timeout=120,
            )
            self.assertNotEqual(py.returncode, 0, py.stdout + py.stderr)
            ps = subprocess.run(
                [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", PS_SCRIPT,
                 "-Domains", domains, "-Out", ps_dir],
                capture_output=True, text=True, timeout=120,
            )
            self.assertNotEqual(ps.returncode, 0, ps.stdout + ps.stderr)

    def test_bom_domain_list_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            domains = os.path.join(tmp, "domains.txt")
            with open(domains, "w", encoding="utf-8-sig", newline="\n") as fh:
                fh.write("# bom fixture\nExample.COM.\nadserver.example.net\n")
            self._assert_parity(domains)


if __name__ == "__main__":
    unittest.main()
