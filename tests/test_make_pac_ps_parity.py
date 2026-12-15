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

    def test_synthetic_overlapping_exception_and_exact_parity(self):
        # Longest-match case the early-return bug got wrong: for
        # host.a.example.com the exact rule a.example.com (3 labels) beats the
        # exception !example.com (2 labels), so the registrable domain keeps
        # all four labels. Both generators must agree on synthetic PSL data,
        # so the scripts are copied into a temp tree with a tiny PSL file.
        with tempfile.TemporaryDirectory() as tmp:
            tree = os.path.join(tmp, "tree")
            scripts_dir = os.path.join(tree, "scripts")
            data_dir = os.path.join(tree, "data")
            os.makedirs(scripts_dir)
            os.makedirs(data_dir)
            for name in ("make_pac.py", "make_pac.ps1"):
                with open(os.path.join(os.path.dirname(PY_SCRIPT), name), "rb") as fh:
                    payload = fh.read()
                with open(os.path.join(scripts_dir, name), "wb") as fh:
                    fh.write(payload)
            with open(os.path.join(data_dir, "public_suffix_list.dat"), "w", encoding="utf-8") as fh:
                fh.write("a.example.com\n!example.com\norg\n")
            domains = os.path.join(tmp, "domains.txt")
            with open(domains, "w", encoding="utf-8") as fh:
                fh.write("host.a.example.com\nwww.example.org\n")
            py_dir = os.path.join(tmp, "py")
            ps_dir = os.path.join(tmp, "ps")
            os.makedirs(py_dir)
            os.makedirs(ps_dir)
            py = subprocess.run(
                [sys.executable, os.path.join(scripts_dir, "make_pac.py"),
                 "-d", domains, "-o", py_dir],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(py.returncode, 0, py.stderr)
            ps = subprocess.run(
                [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", os.path.join(scripts_dir, "make_pac.ps1"),
                 "-Domains", domains, "-Out", ps_dir],
                capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(ps.returncode, 0, ps.stderr)
            for name in OUTPUTS:
                with self.subTest(file=name):
                    self.assertEqual(
                        _digest(os.path.join(py_dir, name)),
                        _digest(os.path.join(ps_dir, name)),
                        "%s differs on synthetic overlapping rules" % name,
                    )
            with open(os.path.join(ps_dir, "blitz-min.pac"), encoding="utf-8") as fh:
                self.assertIn(r"host\.a\.example\.com", fh.read())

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

    def _assert_both_reject(self, domains: str) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            domains_path = os.path.join(tmp, "domains.txt")
            with open(domains_path, "w", encoding="utf-8") as fh:
                fh.write(domains)
            py_dir = os.path.join(tmp, "py")
            ps_dir = os.path.join(tmp, "ps")
            os.makedirs(py_dir)
            os.makedirs(ps_dir)
            py = subprocess.run(
                [sys.executable, PY_SCRIPT, "-d", domains_path, "-o", py_dir],
                capture_output=True, text=True, timeout=120,
            )
            ps = subprocess.run(
                [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", PS_SCRIPT,
                 "-Domains", domains_path, "-Out", ps_dir],
                capture_output=True, text=True, timeout=120,
            )
            self.assertNotEqual(py.returncode, 0, py.stdout + py.stderr)
            self.assertNotEqual(ps.returncode, 0, ps.stdout + ps.stderr)
            for name in OUTPUTS:
                self.assertFalse(os.path.exists(os.path.join(py_dir, name)), name)
                self.assertFalse(os.path.exists(os.path.join(ps_dir, name)), name)

    def test_loose_ip_forms_are_domains_in_both(self):
        # Python ipaddress rejects these as IPv4 literals (leading zero,
        # short form, hex octet), so both treat them as ordinary domains.
        with tempfile.TemporaryDirectory() as tmp:
            domains = os.path.join(tmp, "domains.txt")
            with open(domains, "w", encoding="utf-8") as fh:
                fh.write("example.com\n010.0.0.1\n1.2.3\n0x7f.0.0.1\n256.0.0.1\n")
            self._assert_parity(domains)

    def test_strict_ipv4_and_bracketed_ipv6_rejected_by_both(self):
        self._assert_both_reject("example.com\n127.0.0.1\n")
        self._assert_both_reject("example.com\n[::1]\n")

    def test_idn_psl_punycode_hosts_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            domains = os.path.join(tmp, "domains.txt")
            with open(domains, "w", encoding="utf-8") as fh:
                fh.write(
                    "ads.xn--aroport-bya.ci\n"
                    "ads.xn--55qx5d.cn\n"
                    "example.com\n"
                )
            self._assert_parity(domains)

    def test_bom_domain_list_parity(self):
        with tempfile.TemporaryDirectory() as tmp:
            domains = os.path.join(tmp, "domains.txt")
            with open(domains, "w", encoding="utf-8-sig", newline="\n") as fh:
                fh.write("# bom fixture\nExample.COM.\nadserver.example.net\n")
            self._assert_parity(domains)


if __name__ == "__main__":
    unittest.main()
