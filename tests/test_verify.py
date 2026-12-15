"""Tests for verify: netlog analysis and three-state result classification."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import verify  # noqa: E402


def request_line(src_id: int, url: str) -> str:
    return (
        '{"source":{"id":%d,"start_time":"2026-12-08T00:00:00","type":1},'
        '"params":{"request":{"url":"%s"}}}' % (src_id, url)
    )


def error_line(src_id: int, net_error: int = -102) -> str:
    return (
        '{"source":{"id":%d,"start_time":"2026-12-08T00:00:00","type":1},'
        '"params":{"net_error":%d}}' % (src_id, net_error)
    )


def analyze_lines(lines: list[str], domains) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "netlog.json")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
        return verify.analyze(path, domains=domains)


def ad_code_fixture(codes, blitz: int = 1) -> list[str]:
    lines = []
    for i, code in enumerate(codes):
        lines.append(request_line(i + 1, "https://ads.example.com/px%d.js" % i))
        if code is not None:
            lines.append(error_line(i + 1, code))
    for i in range(blitz):
        lines.append(request_line(1000 + i, "https://blitz.gg/app%d.js" % i))
    return lines


def ad_fixture(total: int, failed: int, blitz: int = 1) -> list[str]:
    lines = []
    for i in range(total):
        lines.append(request_line(i + 1, "https://ads.example.com/px%d.js" % i))
        if i < failed:
            lines.append(error_line(i + 1))
    for i in range(blitz):
        lines.append(request_line(1000 + i, "https://blitz.gg/app%d.js" % i))
    return lines


class ClassifyResultTests(unittest.TestCase):
    def test_no_ads_is_inconclusive(self):
        result = {"ad_total": 0, "ad_failed": 0, "ad_success": 0, "blitz_requests": 1}
        self.assertEqual(verify.classify_result(result), verify.INCONCLUSIVE)

    def test_below_minimum_is_inconclusive(self):
        result = {"ad_total": 4, "ad_failed": 4, "ad_success": 0, "blitz_requests": 1}
        self.assertEqual(verify.classify_result(result), verify.INCONCLUSIVE)

    def test_all_ads_failed_is_pass(self):
        result = {"ad_total": 5, "ad_failed": 5, "ad_success": 0, "blitz_requests": 1}
        self.assertEqual(verify.classify_result(result), verify.PASS)

    def test_any_ad_success_is_fail(self):
        result = {"ad_total": 5, "ad_failed": 4, "ad_success": 1, "blitz_requests": 1}
        self.assertEqual(verify.classify_result(result), verify.FAIL)

    def test_broken_blitz_is_fail(self):
        result = {"ad_total": 5, "ad_failed": 5, "ad_success": 0, "blitz_requests": 0}
        self.assertEqual(verify.classify_result(result), verify.FAIL)


class AnalyzeTests(unittest.TestCase):
    def test_only_blitz_is_inconclusive(self):
        result = analyze_lines(
            [request_line(1, "https://blitz.gg/app.js")], domains={"ads.example.com"}
        )
        self.assertEqual(result["ad_total"], 0)
        self.assertEqual(result["blitz_requests"], 1)
        self.assertEqual(verify.classify_result(result), verify.INCONCLUSIVE)

    def test_all_ads_failed_is_pass(self):
        result = analyze_lines(ad_fixture(5, 5), domains={"ads.example.com"})
        self.assertEqual(result["ad_total"], 5)
        self.assertEqual(result["ad_failed"], 5)
        self.assertEqual(result["ad_success"], 0)
        self.assertEqual(verify.classify_result(result), verify.PASS)

    def test_one_ad_success_is_fail(self):
        result = analyze_lines(ad_fixture(5, 4), domains={"ads.example.com"})
        self.assertEqual(result["ad_total"], 5)
        self.assertEqual(result["ad_failed"], 4)
        self.assertEqual(result["ad_success"], 1)
        self.assertEqual(verify.classify_result(result), verify.FAIL)

    def test_net_error_zero_is_not_blocked(self):
        result = analyze_lines(
            ad_code_fixture([0] * 5), domains={"ads.example.com"})
        self.assertEqual(result["ad_failed"], 0)
        self.assertEqual(result["ad_refused"], 0)
        self.assertEqual(result["ad_success"], 5)
        self.assertEqual(verify.classify_result(result), verify.FAIL)

    def test_generic_abort_is_not_blocked(self):
        result = analyze_lines(
            ad_code_fixture([-2] * 5), domains={"ads.example.com"})
        self.assertEqual(result["ad_failed"], 0)
        self.assertEqual(result["ad_success"], 5)
        self.assertEqual(verify.classify_result(result), verify.FAIL)

    def test_refusal_codes_are_blocked(self):
        result = analyze_lines(
            ad_code_fixture([-102, -105, -130, -102, -130]),
            domains={"ads.example.com"})
        self.assertEqual(result["ad_failed"], 5)
        self.assertEqual(result["ad_refused"], 5)
        self.assertEqual(result["ad_success"], 0)
        self.assertEqual(verify.classify_result(result), verify.PASS)

    def test_mixed_refusal_and_generic_is_fail(self):
        result = analyze_lines(
            ad_code_fixture([-102, -105, -130, -102, -2]),
            domains={"ads.example.com"})
        self.assertEqual(result["ad_failed"], 4)
        self.assertEqual(result["ad_success"], 1)
        self.assertEqual(verify.classify_result(result), verify.FAIL)

    def test_classify_requires_refused_when_present(self):
        result = {"ad_total": 5, "ad_failed": 5, "ad_refused": 4,
                  "ad_success": 1, "blitz_requests": 1}
        self.assertEqual(verify.classify_result(result), verify.FAIL)

    def test_tracker_counted_separately(self):
        lines = [
            request_line(1, "https://www.google-analytics.com/collect"),
            request_line(2, "https://www.googletagmanager.com/gtm.js"),
            request_line(3, "https://connect.facebook.net/en_US/fbevents.js"),
            request_line(4, "https://bat.bing.com/action/0"),
            request_line(5, "https://analytics.tiktok.com/i18n/pixel/events.js"),
            request_line(6, "https://blitz.gg/app.js"),
        ]
        result = analyze_lines(lines, domains={"ads.example.com"})
        self.assertEqual(result["tracker_success"], 5)
        self.assertEqual(result["ad_total"], 0)
        self.assertEqual(result["blitz_requests"], 1)
        self.assertEqual(verify.classify_result(result), verify.INCONCLUSIVE)

    def test_blocked_domain_handles_trailing_dot(self):
        self.assertTrue(verify.blocked_domain("ads.example.com.", {"ads.example.com"}))
        self.assertFalse(verify.blocked_domain("example.com.", {"ads.example.com"}))

    def test_hostname_parsing_handles_userinfo(self):
        result = analyze_lines(
            [request_line(1, "http://user:pass@ads.doubleclick.net/px.js")],
            domains={"ads.doubleclick.net"},
        )
        self.assertEqual(result["ad_total"], 1)
        self.assertEqual(verify.classify_result(result), verify.INCONCLUSIVE)

    def test_ipv6_literal_url_does_not_crash(self):
        result = analyze_lines(
            [request_line(1, "http://[2001:db8::1]/px.js")], domains=set()
        )
        self.assertEqual(result["ad_total"], 0)
        self.assertEqual(result["blitz_requests"], 0)

    def test_hostless_url_does_not_crash(self):
        result = analyze_lines([request_line(1, "not a url")], domains=set())
        self.assertEqual(result["ad_total"], 0)

    def test_notblitz_is_not_a_blitz_host(self):
        # Old suffix check classified the ad blocker's own test host as Blitz,
        # which masked a broken install. Only 5 blocked ads + notblitz.gg means
        # blitz_requests == 0, so the run must FAIL.
        lines = ad_fixture(5, 5, blitz=0)
        lines.append(request_line(999, "https://notblitz.gg/app.js"))
        result = analyze_lines(lines, domains={"ads.example.com"})
        self.assertEqual(result["blitz_requests"], 0)
        self.assertEqual(verify.classify_result(result), verify.FAIL)

    def test_uppercase_blitz_host_is_counted(self):
        result = analyze_lines(
            [request_line(1, "https://WWW.BLITZ.GG/app.js")], domains=set()
        )
        self.assertEqual(result["blitz_requests"], 1)
        self.assertFalse(verify.is_blitz_host("notblitz.gg"))
        self.assertTrue(verify.is_blitz_host("cdn.blitzapp.gg"))
        self.assertTrue(verify.is_blitz_host("iesdev.com"))

    def test_bom_domains_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "domains.txt")
            with open(path, "w", encoding="utf-8-sig") as fh:
                fh.write("# comment\nads.example.com\n")
            old_path, old_cache = verify.DOMAINS, verify._DOMAINS_CACHE
            verify.DOMAINS, verify._DOMAINS_CACHE = path, None
            try:
                self.assertIn("ads.example.com", verify.load_blocked_domains())
            finally:
                verify.DOMAINS, verify._DOMAINS_CACHE = old_path, old_cache

    def test_domains_cache_is_loaded_once(self):
        self.assertIs(verify.load_blocked_domains(), verify.load_blocked_domains())


class NetlogRetentionTests(unittest.TestCase):
    """The netlog holds full URLs and is deleted unless --keep-log is set."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.path = os.path.join(self.tmp, "verify-netlog.json")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{}")

    def tearDown(self):
        self._tmp.cleanup()

    def test_remove_netlog_deletes_existing(self):
        verify._remove_netlog(self.path)
        self.assertFalse(os.path.exists(self.path))

    def test_remove_netlog_missing_file_is_noop(self):
        verify._remove_netlog(os.path.join(self.tmp, "does-not-exist.json"))

    def test_cleanup_keeps_log_when_requested(self):
        with mock.patch.object(verify, "NETLOG", self.path):
            verify._cleanup_netlog(True)
        self.assertTrue(os.path.exists(self.path))

    def test_cleanup_removes_log_by_default(self):
        with mock.patch.object(verify, "NETLOG", self.path):
            verify._cleanup_netlog(False)
        self.assertFalse(os.path.exists(self.path))


class KillBlitzTests(unittest.TestCase):
    def test_kills_and_polls_both_exe_names(self):
        calls = []

        class Result:
            stdout = ""

        def fake_run(args, **kwargs):
            calls.append(list(args))
            return Result()

        with mock.patch.object(verify.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(verify.time, "sleep"):
            verify.kill_blitz()

        taskkills = [call for call in calls if call[0] == "taskkill"]
        self.assertEqual({call[4] for call in taskkills}, {"Blitz.exe", "BlitzReal.exe"})
        tasklists = [call for call in calls if call[0] == "tasklist"]
        filters = " ".join(" ".join(call) for call in tasklists)
        self.assertIn("IMAGENAME eq Blitz.exe", filters)
        self.assertIn("IMAGENAME eq BlitzReal.exe", filters)

    def test_taskkill_and_tasklist_failures_do_not_raise(self):
        failure = verify.subprocess.TimeoutExpired(cmd="taskkill", timeout=15)
        with mock.patch.object(verify.subprocess, "run", side_effect=failure), \
                mock.patch.object(verify.time, "sleep"):
            verify.kill_blitz()
        self.assertFalse(verify._image_running("Blitz.exe"))


if __name__ == "__main__":
    unittest.main()
