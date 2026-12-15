"""Hermetic tests for diagnose.py.

The asar fixture is built from scratch with struct/json, like test_sync_pac.py.
No real Blitz install, process or powershell call is needed: process text is
injected straight into the pure parsers.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import diagnose  # noqa: E402


def build_asar(path: str, version: str) -> None:
    """Write a minimal asar archive containing package.json at the root."""
    package = json.dumps({"name": "blitz-test", "version": version}).encode("utf-8")
    header = {"files": {"package.json": {"offset": "0", "size": str(len(package))}}}
    raw = json.dumps(header).encode("utf-8")
    padded = raw + b"\0" * ((-len(raw)) % 4)
    total = 8 + len(padded)
    with open(path, "wb") as fh:
        fh.write(struct.pack("<IIII", 4, total, total - 8, len(raw)))
        fh.write(padded)
        fh.write(package)


RUNNING_WITH_PAC = (
    "PID: 4242\n"
    "CREATED: 2026-12-08 10:00:00\n"
    "PAC: True\n"
    "SERVER: False\n"
)
RUNNING_WITH_PAC_ISO = (
    "PID: 4242\n"
    "CREATED: 2026-12-08T10:00:00\n"
    "PAC: True\n"
    "SERVER: False\n"
)
RUNNING_WITHOUT_PAC = (
    "PID: 4243\n"
    "CREATED: 2026-12-08 10:01:00\n"
    "PAC: False\n"
    "SERVER: False\n"
)
RUNNING_WITH_PROXY = (
    "PID: 4244\n"
    "CREATED: 2026-12-08 10:02:00\n"
    "PAC: False\n"
    "SERVER: True\n"
)
# Oldest PAC'd main plus a younger PAC-less main (IFEO coexistence shape,
# blocks separated by the query's '---' line).
RUNNING_TWO_MAINS = (
    "PID: 4242\n"
    "CREATED: 2026-12-08T10:00:00\n"
    "PAC: True\n"
    "SERVER: False\n"
    "---\n"
    "PID: 4343\n"
    "CREATED: 2026-12-08T10:05:00\n"
    "PAC: False\n"
    "SERVER: False\n"
    "---\n"
)
POWERSHELL_FAILURE = "Get-CimInstance : Access is denied.\nAt line:1 char:1\n"


class ParseMainProcessTests(unittest.TestCase):
    def test_running_with_pac(self):
        info = diagnose.parse_main_process(RUNNING_WITH_PAC)
        self.assertIsNotNone(info)
        self.assertEqual(info["pid"], 4242)
        self.assertEqual(info["created"], "2026-12-08 10:00:00")
        self.assertTrue(info["has_pac"])
        self.assertFalse(info["has_proxy_server"])

    def test_running_with_iso_created_stamp(self):
        info = diagnose.parse_main_process(RUNNING_WITH_PAC_ISO)
        self.assertIsNotNone(info)
        self.assertEqual(info["created"], "2026-12-08T10:00:00")
        self.assertTrue(info["has_pac"])

    def test_running_without_pac(self):
        info = diagnose.parse_main_process(RUNNING_WITHOUT_PAC)
        self.assertIsNotNone(info)
        self.assertFalse(info["has_pac"])
        self.assertFalse(info["has_proxy_server"])

    def test_running_with_proxy_server(self):
        info = diagnose.parse_main_process(RUNNING_WITH_PROXY)
        self.assertIsNotNone(info)
        self.assertFalse(info["has_pac"])
        self.assertTrue(info["has_proxy_server"])

    def test_none_output_parses_to_none(self):
        self.assertIsNone(diagnose.parse_main_process("NONE"))
        self.assertIsNone(diagnose.parse_main_process(""))

    def test_powershell_failure_text_parses_to_none(self):
        self.assertIsNone(diagnose.parse_main_process(POWERSHELL_FAILURE))

    def test_two_mains_parse_to_two_entries_oldest_first(self):
        infos = diagnose.parse_main_processes(RUNNING_TWO_MAINS)
        self.assertEqual([info["pid"] for info in infos], [4242, 4343])
        self.assertTrue(infos[0]["has_pac"])
        self.assertFalse(infos[1]["has_pac"])

    def test_single_block_parses_to_one_entry(self):
        infos = diagnose.parse_main_processes(RUNNING_WITH_PAC)
        self.assertEqual(len(infos), 1)
        self.assertEqual(infos[0]["pid"], 4242)

    def test_no_main_text_parses_to_empty_list(self):
        self.assertEqual(diagnose.parse_main_processes("NONE"), [])
        self.assertEqual(diagnose.parse_main_processes(""), [])
        self.assertEqual(diagnose.parse_main_processes(POWERSHELL_FAILURE), [])

    def test_parse_main_process_still_returns_first(self):
        info = diagnose.parse_main_process(RUNNING_TWO_MAINS)
        self.assertIsNotNone(info)
        self.assertEqual(info["pid"], 4242)


class ProxySwitchValueTests(unittest.TestCase):
    """The PAC/proxy flags count only with a real, non-empty value."""

    def test_bare_switch_is_false(self):
        self.assertFalse(
            diagnose.command_line_has_proxy_switch_value(
                "--proxy-pac-url --disable-quic", "proxy-pac-url"
            )
        )

    def test_empty_value_is_false(self):
        self.assertFalse(
            diagnose.command_line_has_proxy_switch_value(
                "--proxy-pac-url= --disable-quic", "proxy-pac-url"
            )
        )

    def test_empty_quoted_value_is_false(self):
        self.assertFalse(
            diagnose.command_line_has_proxy_switch_value(
                '--proxy-pac-url="" --disable-quic', "proxy-pac-url"
            )
        )

    def test_data_url_is_true(self):
        self.assertTrue(
            diagnose.command_line_has_proxy_switch_value(
                '--proxy-pac-url="data:application/x-ns-proxy-autoconfig,abc"',
                "proxy-pac-url",
            )
        )

    def test_unquoted_data_url_is_true(self):
        self.assertTrue(
            diagnose.command_line_has_proxy_switch_value(
                "--proxy-pac-url=data:application/x-ns-proxy-autoconfig,abc",
                "proxy-pac-url",
            )
        )

    def test_proxy_server_loopback_is_true(self):
        self.assertTrue(
            diagnose.command_line_has_proxy_switch_value(
                "--proxy-server=127.0.0.1:1234 --disable-quic", "proxy-server"
            )
        )

    def test_longer_switch_suffix_is_false(self):
        self.assertFalse(
            diagnose.command_line_has_proxy_switch_value(
                "--proxy-pac-url-old=data:abc", "proxy-pac-url"
            )
        )

    def test_flag_is_case_insensitive(self):
        self.assertTrue(
            diagnose.command_line_has_proxy_switch_value(
                '--PROXY-PAC-URL="data:abc"', "proxy-pac-url"
            )
        )


class CollectRunningTests(unittest.TestCase):
    def test_with_pac_text(self):
        out = "\n".join(diagnose.collect_running(RUNNING_WITH_PAC))
        self.assertIn("pid 4242", out)
        self.assertIn("--proxy-pac-url: yes", out)
        self.assertIn("--proxy-server: no", out)

    def test_none_text(self):
        out = "\n".join(diagnose.collect_running("NONE"))
        self.assertIn("no Blitz main process running", out)

    def test_failure_text_is_unknown(self):
        out = "\n".join(diagnose.collect_running(POWERSHELL_FAILURE))
        self.assertIn("unknown", out)

    def test_query_failure_is_unknown(self):
        out = "\n".join(diagnose.collect_running(None))
        self.assertIn("unknown (powershell query failed)", out)

    def test_two_mains_lists_every_instance(self):
        out = "\n".join(diagnose.collect_running(RUNNING_TWO_MAINS))
        self.assertIn("2 Blitz main processes running", out)
        self.assertIn("pid 4242", out)
        self.assertIn("pid 4343", out)
        self.assertIn("--proxy-pac-url: yes", out)
        self.assertIn("--proxy-pac-url: no", out)


class FixtureTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.build = os.path.join(self.tmp, "build")
        os.makedirs(self.build)
        self.asar = os.path.join(self.tmp, "app.asar")
        self.domains = os.path.join(self.tmp, "domains.txt")
        self.exe = os.path.join(self.tmp, "Blitz.exe")

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, path: str, text: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def test_collect_blitz_version_and_paths(self):
        build_asar(self.asar, "9.8.7")
        self._write(self.exe, "exe")
        out = "\n".join(diagnose.collect_blitz(self.exe, self.asar))
        self.assertIn("version: 9.8.7", out)
        self.assertIn("Blitz.exe", out)
        self.assertIn("app.asar", out)

    def test_collect_blitz_missing_asar_reports_unknown(self):
        out = "\n".join(diagnose.collect_blitz(self.exe, self.asar))
        self.assertIn("version: unknown", out)
        self.assertIn("(missing)", out)

    def test_collect_pac_reports_state_age_and_domains(self):
        pac = os.path.join(self.build, "blitz-pac-url.txt")
        self._write(pac, "data:,function FindProxyForURL(){}")
        self._write(
            os.path.join(self.build, ".state.json"),
            json.dumps({"version": "3.0.35", "domain_count": 426}),
        )
        self._write(self.domains, "# fixture\nads.example.com\ntracker.example.net\n")

        out = "\n".join(diagnose.collect_pac(self.build, self.domains))
        self.assertIn("blitz-pac-url.txt", out)
        self.assertIn("min old", out)
        self.assertIn("version 3.0.35, 426 domains", out)
        self.assertIn("(2 entries)", out)

    def test_collect_pac_missing_state_and_domains_error(self):
        out = "\n".join(diagnose.collect_pac(self.build, self.domains))
        self.assertIn("(missing)", out)
        self.assertIn("(error:", out)

    def test_collect_logs_tails_last_lines(self):
        self._write(
            os.path.join(self.build, "sync.log"),
            "".join("line %d\n" % i for i in range(1, 10)),
        )
        out = "\n".join(diagnose.collect_logs(self.build))
        self.assertIn("line 9", out)
        self.assertIn("line 5", out)
        self.assertNotIn("line 4", out)
        self.assertIn("update-watch.log (missing)", out)

    def test_collect_wiring_counts_entries(self):
        self._write(
            os.path.join(self.build, "wiring-state.json"),
            json.dumps(
                {"version": 1, "shortcuts": [{"path": "a"}, {"path": "b"}], "runValues": [{"name": "x"}]}
            ),
        )
        out = "\n".join(diagnose.collect_wiring(self.build))
        self.assertIn("2 shortcuts, 1 Run values", out)
        self.assertIn("retarget_shortcuts.ps1 -DryRun", out)

    def test_collect_wiring_wrong_type_is_unknown_not_a_crash(self):
        self._write(
            os.path.join(self.build, "wiring-state.json"),
            json.dumps({"shortcuts": 5, "runValues": "nope"}),
        )
        out = "\n".join(diagnose.collect_wiring(self.build))
        self.assertIn("0 shortcuts, 0 Run values", out)
        self.assertIn("note:", out)
        self.assertIn("shortcuts: unknown", out)
        self.assertIn("runValues: unknown", out)

    def test_collect_wiring_non_object_json_is_unreadable(self):
        self._write(os.path.join(self.build, "wiring-state.json"), "[1, 2, 3]")
        out = "\n".join(diagnose.collect_wiring(self.build))
        self.assertIn("unreadable", out)
        self.assertIn("expected object", out)

    def test_main_prints_sections_with_injected_process(self):
        build_asar(self.asar, "1.2.3")
        self._write(self.exe, "exe")
        self._write(os.path.join(self.build, "blitz-pac-url.txt"), "data:,")
        self._write(
            os.path.join(self.build, ".state.json"),
            json.dumps({"version": "1.2.3", "domain_count": 1}),
        )
        self._write(self.domains, "ads.example.com\n")
        self._write(os.path.join(self.build, "sync.log"), "hello launcher\n")
        self._write(os.path.join(self.build, "wiring-state.json"), "{}")

        argv = [
            "diagnose.py",
            "--build-dir",
            self.build,
            "--domains",
            self.domains,
            "--asar",
            self.asar,
            "--exe",
            self.exe,
        ]
        buffer = io.StringIO()
        with mock.patch.object(diagnose, "query_main_process", return_value=RUNNING_WITH_PAC):
            with mock.patch.object(sys, "argv", argv):
                with contextlib.redirect_stdout(buffer):
                    code = diagnose.main()

        self.assertEqual(code, 0)
        out = buffer.getvalue()
        for expected in (
            "== Blitz ==",
            "version: 1.2.3",
            "== PAC / domains ==",
            "min old",
            "== Running Blitz ==",
            "pid 4242",
            "== Wiring ==",
            "== Logs ==",
            "hello launcher",
            "== Python ==",
            sys.version.split()[0],
        ):
            self.assertIn(expected, out)

    def test_main_does_not_fail_on_missing_build_dir(self):
        build_asar(self.asar, "1.2.3")
        missing_build = os.path.join(self.tmp, "nope")
        argv = [
            "diagnose.py",
            "--build-dir",
            missing_build,
            "--domains",
            self.domains,
            "--asar",
            self.asar,
            "--exe",
            self.exe,
        ]
        buffer = io.StringIO()
        with mock.patch.object(diagnose, "query_main_process", return_value="NONE"):
            with mock.patch.object(sys, "argv", argv):
                with contextlib.redirect_stdout(buffer):
                    code = diagnose.main()
        self.assertEqual(code, 0)
        self.assertIn("no Blitz main process running", buffer.getvalue())


class RedactionTests(unittest.TestCase):
    def test_redact_strips_username_and_url(self):
        text = (
            r"failed at C:\Users\secretuser99\AppData\Local\Blitz\app.log "
            "see https://tracker.example.net/px.gif?sig=TOPSECRET&u=1 done"
        )
        out = diagnose.redact_output(text)
        self.assertNotIn("secretuser99", out)
        self.assertNotIn("tracker.example.net", out)
        self.assertNotIn("TOPSECRET", out)
        self.assertNotIn("px.gif", out)
        self.assertIn("%USERPROFILE%", out)
        self.assertIn("<url-redacted>", out)

    def test_redact_forward_slash_and_spaced_username(self):
        text = (
            "failed at C:/Users/Jane Doe/AppData/Local/Blitz/app.log "
            "and C:\\Users\\Jane Doe\\other.log done"
        )
        out = diagnose.redact_output(text)
        self.assertNotIn("Jane Doe", out)
        self.assertNotIn("Jane", out)
        self.assertEqual(out.count("%USERPROFILE%"), 2)
        self.assertIn("AppData", out)

    def test_main_output_has_no_username_or_url_from_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            build = os.path.join(tmp, "build")
            os.makedirs(build)
            asar = os.path.join(tmp, "app.asar")
            build_asar(asar, "1.2.3")
            exe = os.path.join(tmp, "Blitz.exe")
            with open(exe, "w", encoding="utf-8") as fh:
                fh.write("exe")
            domains = os.path.join(tmp, "domains.txt")
            with open(domains, "w", encoding="utf-8") as fh:
                fh.write("ads.example.com\n")
            with open(os.path.join(build, "sync.log"), "w", encoding="utf-8") as fh:
                fh.write(
                    r"open C:\Users\secretuser99\AppData\sync.log failed "
                    "https://ads.example.net/track?token=TOPSECRET\n"
                )
            argv = [
                "diagnose.py", "--build-dir", build, "--domains", domains,
                "--asar", asar, "--exe", exe,
            ]
            buffer = io.StringIO()
            with mock.patch.object(diagnose, "query_main_process", return_value="NONE"):
                with mock.patch.object(sys, "argv", argv):
                    with contextlib.redirect_stdout(buffer):
                        code = diagnose.main()
            self.assertEqual(code, 0)
            out = buffer.getvalue()
            self.assertNotIn("secretuser99", out)
            self.assertNotIn("ads.example.net", out)
            self.assertNotIn("TOPSECRET", out)
            self.assertIn("%USERPROFILE%", out)


class TailLinesTests(unittest.TestCase):
    def test_large_file_reads_only_the_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "big.log")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("old\n" + "x" * 200000 + "\nnewest\n")
            lines = diagnose.tail_lines(path, 2, limit=1024)
            self.assertEqual(lines[-1], "newest")

    def test_missing_file_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(diagnose.tail_lines(os.path.join(tmp, "nope.log")), [])


class DefaultPathTests(unittest.TestCase):
    def test_missing_localappdata_is_absolute_and_missing(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("LOCALAPPDATA", None)
            asar = diagnose.default_asar_path()
            exe = diagnose.default_exe_path()
        for path in (asar, exe):
            self.assertTrue(os.path.isabs(path))
            self.assertFalse(os.path.exists(path))


class CimSnippetTests(unittest.TestCase):
    def test_created_stamp_is_invariant_iso(self):
        self.assertIn("InvariantCulture", diagnose.PS_QUERY)
        self.assertIn("yyyy-MM-ddTHH:mm:ss", diagnose.PS_QUERY)

    def test_proxy_flags_require_a_value(self):
        self.assertIn(r'--proxy-pac-url=(?:"[^"]+"|[^\s"]+)', diagnose.PS_QUERY)
        self.assertIn(r'--proxy-server=(?:"[^"]+"|[^\s"]+)', diagnose.PS_QUERY)

    def test_process_query_accepts_both_exe_names(self):
        # The IFEO wrapper launches the real exe as BlitzReal.exe.
        self.assertIn("Name='Blitz.exe' OR Name='BlitzReal.exe'", diagnose.PS_QUERY)

    def test_process_query_lists_all_mains_not_oldest_only(self):
        self.assertNotIn("Select-Object -First 1", diagnose.PS_QUERY)
        self.assertIn("foreach ($p in $procs)", diagnose.PS_QUERY)


if __name__ == "__main__":
    unittest.main()
