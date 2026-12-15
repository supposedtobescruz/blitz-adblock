"""Tests for discover_domains: hermetic cookie/netlog/upstream classification."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import discover_domains  # noqa: E402

COOKIE_ROWS = (
    (".doubleclick.net", 3),
    (".adrta.com", 2),
    (".championselect.net", 5),
    (".blitz.gg", 1),
    ("tracker.example.org", 4),
)

NETLOG_URLS = (
    "https://adrta.com/px.gif",
    "https://newads.example.net/a.js",
    "https://championselect.net/data",
    "https://blitz.gg/app.js",
)

DOMAINS_TXT = "doubleclick.net\nstale.example.com\n"

UPSTREAM_TXT = "||adrta.com^\n||ads.example.com^$third-party\n@@||adrta.com^\n"


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _make_cookies_db(path: str) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("create table cookies (host_key text)")
        con.executemany(
            "insert into cookies (host_key) values (?)",
            [(host,) for host, count in COOKIE_ROWS for _ in range(count)],
        )
        con.commit()
    finally:
        con.close()


def _request_line(src_id: int, url: str) -> str:
    return (
        '{"source":{"id":%d,"start_time":"2026-12-08T00:00:00","type":1},'
        '"params":{"request":{"url":"%s"}}}' % (src_id, url)
    )


class Fixture:
    def __init__(self, tmp: str):
        self.cookies = os.path.join(tmp, "Cookies")
        self.netlog = os.path.join(tmp, "netlog.json")
        self.domains = os.path.join(tmp, "domains.txt")
        self.upstream = os.path.join(tmp, "easylist.txt")
        _make_cookies_db(self.cookies)
        _write(self.netlog, "\n".join(
            _request_line(i + 1, url) for i, url in enumerate(NETLOG_URLS)
        ))
        _write(self.domains, DOMAINS_TXT)
        _write(self.upstream, UPSTREAM_TXT)

    def classify(self) -> dict:
        cookies = discover_domains.collect_cookie_hosts(self.cookies)
        netlog = discover_domains.collect_netlog_hosts(self.netlog)
        domains = discover_domains.load_domain_set(self.domains)
        allowlist = discover_domains.load_allowlist()
        upstream = discover_domains.parse_upstream_hosts(self.upstream)
        return discover_domains.classify(
            cookies, netlog, domains, allowlist, upstream
        )


def candidate_by_domain(result: dict, domain: str):
    for row in result["candidates"]:
        if row["domain"] == domain:
            return row
    return None


class CollectTests(unittest.TestCase):
    def test_collect_cookie_hosts_strips_leading_dot(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Fixture(tmp)
            counts = discover_domains.collect_cookie_hosts(fixture.cookies)
        self.assertEqual(counts["adrta.com"], 2)
        self.assertEqual(counts["doubleclick.net"], 3)
        self.assertNotIn(".adrta.com", counts)

    def test_collect_netlog_hosts_streams_urls(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Fixture(tmp)
            counts = discover_domains.collect_netlog_hosts(fixture.netlog)
        self.assertEqual(counts["adrta.com"], 1)
        self.assertEqual(counts["newads.example.net"], 1)

    def test_netlog_duplicate_source_counted_once(self):
        line = _request_line(7, "https://dupe.example.com/a")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "netlog.json")
            _write(path, "\n".join([line, line]))
            counts = discover_domains.collect_netlog_hosts(path)
        self.assertEqual(counts["dupe.example.com"], 1)

    def test_parse_upstream_only_anchored_hosts(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Fixture(tmp)
            hosts = discover_domains.parse_upstream_hosts(fixture.upstream)
        self.assertIn("adrta.com", hosts)
        self.assertIn("ads.example.com", hosts)
        self.assertEqual(len(hosts), 2)

    def test_allowlist_is_suffix_aware(self):
        allowlist = discover_domains.load_allowlist()
        self.assertTrue(discover_domains._suffix_match("cdn.blitz.gg", allowlist))
        self.assertTrue(discover_domains._suffix_match("championselect.net", allowlist))
        self.assertFalse(discover_domains._suffix_match("blitz.gg.evil.com", allowlist))


class WalBackupTests(unittest.TestCase):
    def test_online_backup_includes_wal_pages_while_writer_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "Cookies")
            dst = os.path.join(tmp, "snapshot", "Cookies")
            os.makedirs(os.path.dirname(dst))
            writer = sqlite3.connect(src)
            try:
                writer.execute("pragma journal_mode=wal")
                writer.execute("pragma wal_autocheckpoint=0")
                writer.execute("create table cookies (host_key text)")
                writer.executemany(
                    "insert into cookies (host_key) values (?)",
                    [(".adrta.com",), (".adrta.com",), (".walonly.example",)],
                )
                writer.commit()
                # Keep the writer open so committed pages stay in the -wal file.
                self.assertTrue(os.path.exists(src + "-wal"))
                discover_domains.copy_cookies_db(src, dst)
            finally:
                writer.close()
            counts = discover_domains.collect_cookie_hosts(dst)
        self.assertEqual(counts["adrta.com"], 2)
        self.assertEqual(counts["walonly.example"], 1)


class DefaultPathTests(unittest.TestCase):
    def test_missing_appdata_is_not_cwd_relative(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("APPDATA", None)
            path = discover_domains.default_cookies_path()
        self.assertTrue(os.path.isabs(path))
        self.assertFalse(os.path.exists(path))
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(discover_domains.DiscoveryError) as ctx:
                discover_domains.copy_cookies_db(path, os.path.join(tmp, "Cookies"))
        self.assertIn("not found", str(ctx.exception))


class ClassifyTests(unittest.TestCase):
    def test_new_host_is_candidate_with_upstream_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = Fixture(tmp).classify()
        row = candidate_by_domain(result, "adrta.com")
        self.assertIsNotNone(row)
        self.assertEqual(row["cookies"], 2)
        self.assertEqual(row["netlog"], 1)
        self.assertTrue(row["upstream"])
        self.assertEqual(row["suggestion"], "ADD-CANDIDATE")

    def test_allowlisted_partner_never_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = Fixture(tmp).classify()
        self.assertIsNone(candidate_by_domain(result, "championselect.net"))
        self.assertIsNone(candidate_by_domain(result, "blitz.gg"))

    def test_covered_domain_not_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = Fixture(tmp).classify()
        self.assertIsNone(candidate_by_domain(result, "doubleclick.net"))
        self.assertEqual(result["summary"]["covered_domains"], 1)

    def test_prune_review_contains_absent_fixture_domain(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = Fixture(tmp).classify()
        domains = [row["domain"] for row in result["prune_review"]]
        self.assertIn("stale.example.com", domains)
        self.assertNotIn("doubleclick.net", domains)
        note = result["prune_review"][0]["note"]
        self.assertIn("review only", note)

    def test_grouping_collapses_subdomain_to_registrable(self):
        cookies = {"ck.silvermob.com": 2, "silvermob.com": 1}
        result = discover_domains.classify(cookies, {}, [], set(), set())
        row = candidate_by_domain(result, "silvermob.com")
        self.assertEqual(row["cookies"], 3)
        self.assertEqual(row["hosts"], ["ck.silvermob.com", "silvermob.com"])

    def test_public_suffix_hosts_are_not_candidates_but_stay_observed(self):
        cookies = {"co.uk": 7, "ads.example.com": 2}
        result = discover_domains.classify(cookies, {}, [], set(), set())
        self.assertIsNone(candidate_by_domain(result, "co.uk"))
        self.assertIsNotNone(candidate_by_domain(result, "example.com"))
        self.assertEqual(result["summary"]["observed_hosts"], 2)

    def test_suggestion_tiers(self):
        cookies = {
            "upstream-one.com": 1,
            "linkedin.com": 4,
            "weak-one.com": 1,
        }
        result = discover_domains.classify(
            cookies, {}, [], set(), {"upstream-one.com"}
        )
        self.assertEqual(
            candidate_by_domain(result, "upstream-one.com")["suggestion"],
            "ADD-CANDIDATE",
        )
        self.assertEqual(
            candidate_by_domain(result, "linkedin.com")["suggestion"], "REVIEW"
        )
        self.assertEqual(
            candidate_by_domain(result, "weak-one.com")["suggestion"],
            "WEAK-REVIEW",
        )


class MainTests(unittest.TestCase):
    def _run(self, fixture: Fixture, *extra):
        args = [
            "--cookies", fixture.cookies,
            "--netlog", fixture.netlog,
            "--domains", fixture.domains,
            "--easylist", fixture.upstream,
        ] + list(extra)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = discover_domains.main(args)
        return code, out.getvalue()

    def test_json_mode_parses(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Fixture(tmp)
            code, output = self._run(fixture, "--json")
        self.assertEqual(code, 0)
        parsed = json.loads(output)
        row = candidate_by_domain(parsed, "adrta.com")
        self.assertIsNotNone(row)
        self.assertTrue(row["upstream"])
        self.assertEqual(row["suggestion"], "ADD-CANDIDATE")
        self.assertEqual(parsed["summary"]["candidates"], len(parsed["candidates"]))

    def test_emit_domain_lines_does_not_edit_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Fixture(tmp)
            with open(fixture.domains, encoding="utf-8") as fh:
                before = fh.read()
            code, output = self._run(fixture, "--emit-domain-lines")
            with open(fixture.domains, encoding="utf-8") as fh:
                after = fh.read()
        self.assertEqual(code, 0)
        self.assertEqual(before, after)
        self.assertIn("adrta.com  # cookies:2 upstream:yes", output)

    def test_markdown_out_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Fixture(tmp)
            report = os.path.join(tmp, "report.md")
            code, _ = self._run(fixture, "--out", report)
            with open(report, encoding="utf-8") as fh:
                text = fh.read()
        self.assertEqual(code, 0)
        self.assertIn("## PRUNE-REVIEW", text)
        self.assertIn("## REVIEW", text)
        self.assertIn("## WEAK-REVIEW", text)
        self.assertIn("stale.example.com", text)

    def test_out_aliasing_an_input_exits_2_without_writing(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Fixture(tmp)
            with open(fixture.domains, encoding="utf-8") as fh:
                before = fh.read()
            # Alias via a symlinked-style ".." path and via the plain path.
            alias = os.path.join(tmp, "sub", "..", "domains.txt")
            code, _ = self._run(fixture, "--out", alias)
            self.assertEqual(code, 2)
            with open(fixture.domains, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), before)

            code, _ = self._run(fixture, "--out", fixture.netlog)
            self.assertEqual(code, 2)

            allowlist = os.path.join(tmp, "allow.txt")
            _write(allowlist, "example.org\n")
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                code = discover_domains.main([
                    "--cookies", fixture.cookies,
                    "--netlog", fixture.netlog,
                    "--domains", fixture.domains,
                    "--allowlist", allowlist,
                    "--out", allowlist,
                ])
            self.assertEqual(code, 2)
            with open(allowlist, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "example.org\n")

    def test_missing_cookies_db_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Fixture(tmp)
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                code = discover_domains.main([
                    "--cookies", os.path.join(tmp, "nope"),
                    "--netlog", fixture.netlog,
                    "--domains", fixture.domains,
                ])
        self.assertEqual(code, 2)
        self.assertIn("cookies database not found", err.getvalue())


if __name__ == "__main__":
    unittest.main()
