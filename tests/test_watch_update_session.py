"""Tests for watch_update session mode: the version-change predicate and loop.

Everything is injected: no real subprocess, Blitz, PowerShell or sleep.
"""

from __future__ import annotations

import os
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import watch_update  # noqa: E402
import diagnose  # noqa: E402

GRACE = 600


class DecideTests(unittest.TestCase):
    def test_unchanged_version_is_noop(self):
        self.assertEqual(
            watch_update.decide_on_version_change(
                version_changed=False,
                has_pac=False,
                process_age_seconds=1,
                grace_seconds=GRACE,
            ),
            "none",
        )

    def test_changed_with_pac_is_noop(self):
        self.assertEqual(
            watch_update.decide_on_version_change(
                version_changed=True,
                has_pac=True,
                process_age_seconds=99999,
                grace_seconds=GRACE,
            ),
            "none",
        )

    def test_changed_without_pac_young_process_restarts(self):
        self.assertEqual(
            watch_update.decide_on_version_change(
                version_changed=True,
                has_pac=False,
                process_age_seconds=30,
                grace_seconds=GRACE,
            ),
            "restart",
        )

    def test_changed_without_pac_old_process_defers(self):
        self.assertEqual(
            watch_update.decide_on_version_change(
                version_changed=True,
                has_pac=False,
                process_age_seconds=GRACE + 1,
                grace_seconds=GRACE,
            ),
            "defer",
        )

    def test_grace_boundary_is_not_young(self):
        self.assertEqual(
            watch_update.decide_on_version_change(
                version_changed=True,
                has_pac=False,
                process_age_seconds=GRACE,
                grace_seconds=GRACE,
            ),
            "defer",
        )

    def test_changed_without_pac_unknown_age_defers(self):
        self.assertEqual(
            watch_update.decide_on_version_change(
                version_changed=True,
                has_pac=False,
                process_age_seconds=None,
                grace_seconds=GRACE,
            ),
            "defer",
        )

    def test_changed_with_unknown_pac_defers(self):
        self.assertEqual(
            watch_update.decide_on_version_change(
                version_changed=True,
                has_pac=None,
                process_age_seconds=10,
                grace_seconds=GRACE,
            ),
            "defer",
        )


class DecideOnProcessesTests(unittest.TestCase):
    """Every coexisting main counts, not just the oldest."""

    def _decide(self, processes):
        return watch_update.decide_on_processes(
            version_changed=True, processes=processes, grace_seconds=GRACE
        )

    def test_oldest_pac_youngest_pacless_young_restarts(self):
        self.assertEqual(
            self._decide(
                [
                    {"pid": 111, "has_pac": True, "age_seconds": 7200},
                    {"pid": 222, "has_pac": False, "age_seconds": 20},
                ]
            ),
            "restart",
        )

    def test_pacless_old_session_defers_even_with_pac_instance(self):
        self.assertEqual(
            self._decide(
                [
                    {"pid": 111, "has_pac": True, "age_seconds": 20},
                    {"pid": 222, "has_pac": False, "age_seconds": 7200},
                ]
            ),
            "defer",
        )

    def test_all_pac_is_none(self):
        self.assertEqual(
            self._decide(
                [
                    {"pid": 111, "has_pac": True, "age_seconds": 7200},
                    {"pid": 222, "has_pac": True, "age_seconds": 20},
                ]
            ),
            "none",
        )

    def test_unknown_instance_defers(self):
        self.assertEqual(
            self._decide([{"pid": 111, "has_pac": None, "age_seconds": 20}]),
            "defer",
        )
        self.assertEqual(self._decide([]), "defer")
        self.assertEqual(self._decide(None), "defer")

    def test_unchanged_version_is_none(self):
        self.assertEqual(
            watch_update.decide_on_processes(
                version_changed=False,
                processes=[{"pid": 111, "has_pac": False, "age_seconds": 1}],
                grace_seconds=GRACE,
            ),
            "none",
        )


class SessionWatchTests(unittest.TestCase):
    def _run(self, versions, pids, info, *, max_polls, started="1.0.0",
             sync_result=True, clear_requires_stop=False):
        calls = []
        logs = []
        slept = []

        def version_fn():
            calls.append("version")
            value = versions.pop(0)
            return value

        def pids_fn():
            calls.append("pids")
            value = pids.pop(0) if pids else []
            return value

        def record(name):
            def inner():
                calls.append(name)
                return True

            return inner

        def sync_fn():
            calls.append("sync")
            return sync_result

        def clear_fn():
            calls.append("clear")
            if clear_requires_stop and "stop" not in calls:
                raise AssertionError("cache clear ran before Blitz was stopped (dirs locked)")
            return True

        outcome = watch_update.session_watch(
            version_fn=version_fn,
            info_fn=lambda: (calls.append("info"), info)[1],
            pids_fn=pids_fn,
            sync_fn=sync_fn,
            clear_cache_fn=clear_fn,
            stop_fn=record("stop"),
            launch_fn=record("launch"),
            log_fn=logs.append,
            sleep_fn=slept.append,
            poll_seconds=0,
            max_polls=max_polls,
            grace_seconds=GRACE,
            started_version=started,
        )
        return outcome, calls, logs, slept

    def test_young_pacless_relaunch_restarts_in_order(self):
        outcome, calls, logs, _ = self._run(
            versions=["1.0.0", "1.0.0", "1.1.0"],
            pids=[[10], [10], [10]],
            info={"pid": 10, "has_pac": False, "age_seconds": 20},
            max_polls=5,
        )
        self.assertEqual(outcome, "restarted")
        self.assertEqual(calls.count("version"), 3)
        self.assertEqual(
            [c for c in calls if c in ("sync", "clear", "stop", "launch")],
            ["sync", "stop", "clear", "launch"],
        )
        self.assertTrue(any("restarting" in line for line in logs))

    def test_sync_failure_defers_without_stop_clear_or_launch(self):
        outcome, calls, logs, _ = self._run(
            versions=["1.0.0", "1.1.0"],
            pids=[[10], [10]],
            info={"pid": 10, "has_pac": False, "age_seconds": 20},
            max_polls=3,
            sync_result=False,
        )
        self.assertEqual(outcome, "deferred")
        self.assertEqual([c for c in calls if c in ("sync", "clear", "stop", "launch")], ["sync"])
        self.assertTrue(any("deferring" in line for line in logs))

    def test_clear_runs_only_after_stop_locked_dir_scenario(self):
        outcome, calls, _, _ = self._run(
            versions=["1.0.0", "1.1.0"],
            pids=[[10], [10]],
            info={"pid": 10, "has_pac": False, "age_seconds": 20},
            max_polls=3,
            clear_requires_stop=True,
        )
        self.assertEqual(outcome, "restarted")
        self.assertEqual(
            [c for c in calls if c in ("sync", "stop", "clear", "launch")],
            ["sync", "stop", "clear", "launch"],
        )

    def test_two_mains_oldest_pac_youngest_pacless_young_restarts(self):
        # Regression: judging only the oldest (PAC'd, old) main would miss
        # the updater's young PAC-less relaunch entirely.
        outcome, calls, _, _ = self._run(
            versions=["1.0.0", "1.1.0"],
            pids=[[111, 222], [111, 222]],
            info=[
                {"pid": 111, "has_pac": True, "age_seconds": 7200},
                {"pid": 222, "has_pac": False, "age_seconds": 20},
            ],
            max_polls=3,
        )
        self.assertEqual(outcome, "restarted")
        self.assertEqual(
            [c for c in calls if c in ("sync", "clear", "stop", "launch")],
            ["sync", "stop", "clear", "launch"],
        )

    def test_old_pacless_process_defers_and_never_stops_blitz(self):
        outcome, calls, logs, _ = self._run(
            versions=["1.0.0", "1.1.0"],
            pids=[[10], [10]],
            info={"pid": 10, "has_pac": False, "age_seconds": 7200},
            max_polls=5,
        )
        self.assertEqual(outcome, "deferred")
        self.assertNotIn("stop", calls)
        self.assertNotIn("launch", calls)
        self.assertNotIn("sync", calls)
        self.assertTrue(any("deferring" in line for line in logs))

    def test_unknown_info_defers(self):
        outcome, calls, _, _ = self._run(
            versions=["1.0.0", "1.1.0"],
            pids=[[10], [10]],
            info=None,
            max_polls=3,
        )
        self.assertEqual(outcome, "deferred")
        self.assertNotIn("stop", calls)

    def test_changed_with_pac_reports_already_pac(self):
        outcome, calls, logs, _ = self._run(
            versions=["1.0.0", "1.1.0"],
            pids=[[10], [10]],
            info={"pid": 10, "has_pac": True, "age_seconds": 10},
            max_polls=3,
        )
        self.assertEqual(outcome, "already-pac")
        self.assertFalse(
            [c for c in calls if c in ("sync", "clear", "stop", "launch")]
        )
        self.assertTrue(any("already has" in line for line in logs))

    def test_app_closed_stops_without_actions(self):
        outcome, calls, _, _ = self._run(
            versions=["1.0.0"],
            pids=[[10], []],
            info=None,
            max_polls=5,
        )
        self.assertEqual(outcome, "app-closed")
        self.assertFalse(
            [c for c in calls if c in ("sync", "clear", "stop", "launch")]
        )
        # The version is never probed after the process disappears.
        self.assertEqual(calls.count("version"), 1)

    def test_timeout_is_bounded_by_max_polls(self):
        outcome, calls, _, slept = self._run(
            versions=["1.0.0"] * 3,
            pids=[[10]] * 3,
            info=None,
            max_polls=3,
        )
        self.assertEqual(outcome, "timeout")
        self.assertEqual(calls.count("version"), 3)
        self.assertEqual(len(slept), 3)

    def test_zero_max_polls_does_nothing(self):
        outcome, calls, _, _ = self._run(
            versions=[],
            pids=[[10]],
            info=None,
            max_polls=0,
        )
        self.assertEqual(outcome, "timeout")
        self.assertEqual(calls, [])

    def test_transient_none_version_is_treated_as_unchanged(self):
        outcome, calls, _, _ = self._run(
            versions=[None, "1.0.0", None, "1.0.0"],
            pids=[[10], [10], [10], [10]],
            info=None,
            max_polls=4,
        )
        self.assertEqual(outcome, "timeout")
        self.assertEqual(calls.count("version"), 4)
        self.assertNotIn("info", calls)


class ProcessAgeTests(unittest.TestCase):
    def test_bad_stamp_is_unknown(self):
        self.assertIsNone(watch_update.process_age_seconds(""))

    def test_unparsable_stamp_is_unknown(self):
        self.assertIsNone(watch_update.process_age_seconds("not a date"))

    def test_iso_t_stamp_parses(self):
        created = "2026-12-08T10:00:00"
        now = time.mktime(time.strptime(created, "%Y-%m-%dT%H:%M:%S")) + 90
        self.assertAlmostEqual(
            watch_update.process_age_seconds(created, now=now), 90.0, places=3
        )

    def test_legacy_space_stamp_still_parses(self):
        created = "2026-12-08 10:00:00"
        now = time.mktime(time.strptime(created, "%Y-%m-%d %H:%M:%S")) + 90
        self.assertAlmostEqual(
            watch_update.process_age_seconds(created, now=now), 90.0, places=3
        )


class PacFlagFixtureTests(unittest.TestCase):
    """The shared PAC flag check needs a real value, not just the substring."""

    def test_bare_switch_is_false(self):
        self.assertFalse(
            diagnose.command_line_has_proxy_switch_value(
                "--proxy-pac-url --disable-quic", "proxy-pac-url"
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


class SummarizeProcessesTests(unittest.TestCase):
    def test_any_pacless_wins_with_youngest_pacless_age(self):
        summary = watch_update.summarize_main_processes(
            [
                {"pid": 111, "has_pac": True, "age_seconds": 7200},
                {"pid": 222, "has_pac": False, "age_seconds": 7200},
                {"pid": 333, "has_pac": False, "age_seconds": 20},
            ]
        )
        self.assertEqual(summary["pid"], 333)
        self.assertFalse(summary["has_pac"])
        self.assertEqual(summary["age_seconds"], 20)

    def test_all_pac_summary_is_pac(self):
        summary = watch_update.summarize_main_processes(
            [
                {"pid": 111, "has_pac": True, "age_seconds": 7200},
                {"pid": 222, "has_pac": True, "age_seconds": 20},
            ]
        )
        self.assertTrue(summary["has_pac"])

    def test_unknown_flag_stays_unknown(self):
        summary = watch_update.summarize_main_processes(
            [{"pid": 111, "has_pac": None, "age_seconds": 20}]
        )
        self.assertIsNone(summary["has_pac"])

    def test_empty_is_none(self):
        self.assertIsNone(watch_update.summarize_main_processes([]))


class MainProcessesInfoTests(unittest.TestCase):
    def _run_info(self, stdout):
        proc = mock.Mock(returncode=0, stdout=stdout)
        with mock.patch.object(watch_update, "shutil") as shutil_mock:
            shutil_mock.which.return_value = "powershell"
            with mock.patch.object(watch_update.subprocess, "run", return_value=proc):
                return watch_update.main_processes_info()

    def test_two_mains_both_reported(self):
        now = time.time()
        old = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - 7200))
        young = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - 20))
        stdout = (
            "PID: 111\nCREATED: %s\nPAC: True\n---\n"
            "PID: 222\nCREATED: %s\nPAC: False\n---\n" % (old, young)
        )
        infos = self._run_info(stdout)
        self.assertEqual([i["pid"] for i in infos], [111, 222])
        self.assertTrue(infos[0]["has_pac"])
        self.assertFalse(infos[1]["has_pac"])
        self.assertLess(infos[1]["age_seconds"], 120)

        summary = watch_update.summarize_main_processes(infos)
        self.assertFalse(summary["has_pac"])
        self.assertEqual(summary["pid"], 222)

    def test_none_output_is_empty_list(self):
        self.assertEqual(self._run_info("NONE"), [])


class ProxyModeDecisionTests(unittest.TestCase):
    """A proxy-server instance is already filtered, like a PAC instance."""

    def test_proxy_server_instance_needs_no_restart(self):
        self.assertEqual(
            watch_update.decide_on_processes(
                version_changed=True,
                processes=[{"pid": 1, "has_pac": False, "has_proxy_server": True, "age_seconds": 20}],
                grace_seconds=GRACE,
            ),
            "none",
        )
        self.assertEqual(
            watch_update.decide_on_version_change(
                version_changed=True, has_pac=False, has_proxy_server=True,
                process_age_seconds=20, grace_seconds=GRACE,
            ),
            "none",
        )

    def test_young_instance_without_either_switch_restarts(self):
        self.assertEqual(
            watch_update.decide_on_processes(
                version_changed=True,
                processes=[{"pid": 1, "has_pac": False, "has_proxy_server": False, "age_seconds": 20}],
                grace_seconds=GRACE,
            ),
            "restart",
        )

    def test_main_processes_info_parses_server_flag(self):
        now = time.time()
        young = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now - 20))
        stdout = "PID: 222\nCREATED: %s\nPAC: False\nSERVER: True\n---\n" % young
        proc = mock.Mock(returncode=0, stdout=stdout)
        with mock.patch.object(watch_update, "shutil") as shutil_mock:
            shutil_mock.which.return_value = "powershell"
            with mock.patch.object(watch_update.subprocess, "run", return_value=proc):
                infos = watch_update.main_processes_info()
        self.assertEqual(len(infos), 1)
        self.assertTrue(infos[0]["has_proxy_server"])
        self.assertFalse(infos[0]["has_pac"])


class RestartBlitzTests(unittest.TestCase):
    def test_proxy_mode_restarts_via_launcher_with_env(self):
        with mock.patch.object(watch_update.subprocess, "Popen") as popen:
            ok = watch_update.launch_via_launcher(proxy_mode=True)
        self.assertTrue(ok)
        args, kwargs = popen.call_args
        self.assertIn("launch_noads.ps1", args[0][-1])
        self.assertEqual(kwargs["env"]["BLITZ_NOADS_USE_PROXY"], "1")

    def test_pac_mode_restart_uses_direct_launch(self):
        with mock.patch.object(watch_update, "launch_with_pac") as direct, \
                mock.patch.object(watch_update.subprocess, "Popen") as popen:
            watch_update.restart_blitz(proxy_mode=False)
        direct.assert_called_once()
        popen.assert_not_called()

    def test_proxy_mode_falls_back_to_direct_on_launcher_failure(self):
        with mock.patch.object(watch_update, "launch_via_launcher", return_value=False), \
                mock.patch.object(watch_update, "launch_with_pac") as direct:
            watch_update.restart_blitz(proxy_mode=True)
        direct.assert_called_once()


class CimSnippetTests(unittest.TestCase):
    def test_created_stamp_is_invariant_iso(self):
        self.assertIn("InvariantCulture", watch_update.PS_MAIN_PROCESS)
        self.assertIn("yyyy-MM-ddTHH:mm:ss", watch_update.PS_MAIN_PROCESS)

    def test_pac_flag_requires_a_value(self):
        self.assertIn(
            r'--proxy-pac-url=(?:"[^"]+"|[^\s"]+)', watch_update.PS_MAIN_PROCESS
        )

    def test_process_query_accepts_both_exe_names(self):
        # The IFEO wrapper launches the real exe as BlitzReal.exe.
        self.assertIn(
            "Name='Blitz.exe' OR Name='BlitzReal.exe'", watch_update.PS_MAIN_PROCESS
        )

    def test_process_query_lists_all_mains_not_oldest_only(self):
        self.assertNotIn("Select-Object -First 1", watch_update.PS_MAIN_PROCESS)
        self.assertIn("foreach ($p in $procs)", watch_update.PS_MAIN_PROCESS)


if __name__ == "__main__":
    unittest.main()
