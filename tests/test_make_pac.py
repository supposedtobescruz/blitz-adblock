"""Tests for make_pac: PSL-aware collapsing and compact PAC behaviour."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import make_pac  # noqa: E402

NODE = shutil.which("node")


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _run_pac(pac: str, hosts: list[str]) -> dict:
    """Evaluate a PAC with node and return {host: FindProxyForURL result}."""
    if not NODE:
        raise unittest.SkipTest("node not available")
    with tempfile.TemporaryDirectory() as tmp:
        pac_path = os.path.join(tmp, "test.pac")
        hosts_path = os.path.join(tmp, "hosts.json")
        _write(pac_path, pac)
        _write(hosts_path, json.dumps(hosts))
        # Run with -e instead of a script file: node 24 on this Windows host
        # crashes at shutdown when the entry point is a .js file launched from
        # Python subprocess, but the same code via -e is stable.
        code = (
            "const fs=require('fs');"
            "eval(fs.readFileSync(process.argv[1],'utf8'));"
            "const hosts=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));"
            "process.stdout.write(JSON.stringify(hosts.map(function(h){"
            "return [h,FindProxyForURL('https://'+h+'/',h)];})));"
        )
        proc = subprocess.run(
            [NODE, "-e", code, pac_path, hosts_path],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if proc.returncode != 0:
            raise AssertionError("node failed: %s" % proc.stderr)
        return dict(json.loads(proc.stdout))


class RegistrableDomainTests(unittest.TestCase):
    def test_uk_registrable_domain(self):
        self.assertEqual(make_pac.registrable_domain("example.co.uk"), "example.co.uk")
        self.assertEqual(make_pac.registrable_domain("a.b.example.co.uk"), "example.co.uk")

    def test_private_suffix_keeps_full_host(self):
        self.assertEqual(
            make_pac.registrable_domain("dn0qt3r0xannq.cloudfront.net"),
            "dn0qt3r0xannq.cloudfront.net",
        )
        self.assertEqual(
            make_pac.registrable_domain("other-dist.cloudfront.net"),
            "other-dist.cloudfront.net",
        )

    def test_public_suffix_detection(self):
        self.assertTrue(make_pac.is_public_suffix("com.tr"))
        self.assertTrue(make_pac.is_public_suffix("cloudfront.net"))
        self.assertTrue(make_pac.is_public_suffix("co.uk"))
        self.assertFalse(make_pac.is_public_suffix("example.com"))
        self.assertEqual(make_pac.registrable_domain("com.tr"), "com.tr")
        self.assertEqual(make_pac.registrable_domain("anything.com.tr"), "anything.com.tr")

    def test_bing_collapses_to_registrable(self):
        # bing.com is a real registrable domain; c.bing.com intentionally blocks
        # all of bing.com inside the Blitz-scoped PAC. Only suffix bugs are fixed.
        self.assertEqual(make_pac.registrable_domain("c.bing.com"), "bing.com")
        self.assertEqual(make_pac.registrable_domain("x.bing.com"), "bing.com")

    def test_wildcard_and_exception_rules(self):
        self.assertTrue(make_pac.is_public_suffix("foo.ck"))
        self.assertEqual(make_pac.registrable_domain("www.foo.ck"), "www.foo.ck")
        # !www.ck is an exception rule: www.ck itself is registrable.
        self.assertEqual(make_pac.registrable_domain("www.ck"), "www.ck")
        self.assertEqual(make_pac.registrable_domain("a.www.ck"), "www.ck")

    def test_lowercase_and_trailing_dot(self):
        self.assertEqual(make_pac.registrable_domain("Example.COM."), "example.com")
        self.assertEqual(make_pac.registrable_domain("ADFORM.NET"), "adform.net")

    def test_ip_literals_returned_unchanged(self):
        self.assertEqual(make_pac.registrable_domain("127.0.0.1"), "127.0.0.1")
        self.assertEqual(make_pac.registrable_domain("10.0.0.255"), "10.0.0.255")
        self.assertEqual(make_pac.registrable_domain("[2001:db8::1]"), "[2001:db8::1]")

    def test_longest_match_wins_over_exception(self):
        # Synthetic rules: an exact rule longer than the matching exception
        # must prevail, because the PSL picks the longest match.
        suffixes = (
            frozenset({"a.b.example.com"}),
            frozenset(),
            frozenset({"b.example.com"}),
        )
        self.assertTrue(make_pac.is_public_suffix("a.b.example.com", suffixes))
        self.assertEqual(
            make_pac.registrable_domain("a.b.example.com", suffixes),
            "a.b.example.com",
        )


class LoadDomainsTests(unittest.TestCase):
    def _load(self, text: str) -> list[str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "domains.txt")
            _write(path, text)
            return make_pac.load_domains(path)

    def test_comments_blanks_dedupe_lowercase(self):
        self.assertEqual(
            self._load("# comment\n\nExample.COM.\nexample.com\n  ads.example.com  \n"),
            ["example.com", "ads.example.com"],
        )

    def test_public_suffix_rejected_with_name(self):
        with self.assertRaises(ValueError) as ctx:
            self._load("example.com\ncom.tr\n")
        self.assertIn("com.tr", str(ctx.exception))

    def test_cloudfront_net_rejected_as_suffix(self):
        with self.assertRaises(ValueError) as ctx:
            self._load("cloudfront.net\n")
        self.assertIn("cloudfront.net", str(ctx.exception))

    def test_invalid_labels_rejected(self):
        for bad in ("bad..com", ".com", "bad host.com", "trailingdot.com.."):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self._load(bad + "\n")

    def test_ip_literals_rejected_with_name(self):
        for bad in ("127.0.0.1", "::1", "2001:db8::1"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as ctx:
                    self._load(bad + "\n")
                self.assertIn(bad, str(ctx.exception))

    def test_utf8_bom_is_stripped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "domains.txt")
            with open(path, "w", encoding="utf-8-sig") as fh:
                fh.write("# comment\nads.example.com\n")
            self.assertEqual(make_pac.load_domains(path), ["ads.example.com"])


class BaseDomainsTests(unittest.TestCase):
    def test_base_domains_use_registrable_domain(self):
        bases = make_pac.base_domains(
            ["dn0qt3r0xannq.cloudfront.net", "c.bing.com", "example.co.uk"]
        )
        self.assertEqual(
            bases,
            ["bing.com", "dn0qt3r0xannq.cloudfront.net", "example.co.uk"],
        )


class CompactPacNodeTests(unittest.TestCase):
    def setUp(self):
        self.domains = [
            "dn0qt3r0xannq.cloudfront.net",
            "c.bing.com",
            "adform.net",
        ]
        self.pac = make_pac.compact_pac(self.domains)
        self.hosts = [
            "anything.com.tr",
            "other-dist.cloudfront.net",
            "dn0qt3r0xannq.cloudfront.net",
            "x.bing.com",
            "ADFORM.NET",
            "adform.net.",
        ]
        self.results = _run_pac(self.pac, self.hosts)

    def test_non_suffix_hosts_direct(self):
        self.assertEqual(self.results["anything.com.tr"], "DIRECT")
        self.assertEqual(self.results["other-dist.cloudfront.net"], "DIRECT")

    def test_specific_cloudfront_host_proxied(self):
        self.assertEqual(
            self.results["dn0qt3r0xannq.cloudfront.net"], make_pac.BLOCK_PROXY
        )

    def test_registrable_bing_proxied(self):
        self.assertEqual(self.results["x.bing.com"], make_pac.BLOCK_PROXY)

    def test_case_and_trailing_dot_normalized(self):
        self.assertEqual(self.results["ADFORM.NET"], make_pac.BLOCK_PROXY)
        self.assertEqual(self.results["adform.net."], make_pac.BLOCK_PROXY)


if __name__ == "__main__":
    unittest.main()
