"""Tests for watch_update: updater log classification and log tailing."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import watch_update  # noqa: E402

# Verbatim lines from Blitz 3.0.35 app.log.
NO_UPDATE_LINE = (
    "info [2026-11-6 19:41:52] Update for version 3.0.35 is not available "
    "(latest version: 3.0.35, downgrade is disallowed)."
)
UPDATE_LINE = (
    "info [2026-11-6 19:45:52] Found version 3.0.36 "
    "(url: https://update.blitz.gg/blitz-3.0.36.exe)"
)


class ClassifyTests(unittest.TestCase):
    def test_no_update_line_is_none_verdict(self):
        self.assertEqual(watch_update.classify([NO_UPDATE_LINE]), "none")

    def test_found_version_is_update_verdict(self):
        self.assertEqual(watch_update.classify([UPDATE_LINE]), "update")

    def test_checking_for_update_is_undecided(self):
        self.assertIsNone(
            watch_update.classify(["info [2026-11-6 19:41:51] Checking for update"])
        )

    def test_checking_for_update_failed_is_not_a_definitive_none(self):
        self.assertIsNone(
            watch_update.classify(
                ["info [2026-11-6 19:41:51] Checking for update failed"]
            )
        )

    def test_failed_check_then_found_version_is_update(self):
        failed = "info [2026-11-6 19:41:51] Checking for update failed"
        self.assertEqual(watch_update.classify([failed, UPDATE_LINE]), "update")

    def test_unrelated_lines_are_undecided(self):
        self.assertIsNone(
            watch_update.classify(
                ["info [2026-11-6 19:41:50] Loaded registry entries", ""]
            )
        )

    def test_line_with_both_markers_prefers_update_because_update_found_is_checked_first(self):
        # classify() checks UPDATE_FOUND before NO_UPDATE inside a line. A
        # contradictory line is not produced by Blitz; this pins precedence.
        line = NO_UPDATE_LINE + " " + UPDATE_LINE
        self.assertEqual(watch_update.classify([line]), "update")

    def test_update_beats_none_regardless_of_order_in_one_chunk(self):
        self.assertEqual(watch_update.classify([NO_UPDATE_LINE, UPDATE_LINE]), "update")
        self.assertEqual(watch_update.classify([UPDATE_LINE, NO_UPDATE_LINE]), "update")

    def test_case_insensitive(self):
        self.assertEqual(watch_update.classify([" FOUND VERSION 9.9.9 "]), "update")
        self.assertEqual(watch_update.classify(["update IS NOT AVAILABLE"]), "none")


class ReadSinceTests(unittest.TestCase):
    def _write(self, path: str, text: str, mode: str = "w") -> None:
        with open(path, mode, encoding="utf-8", newline="") as fh:
            fh.write(text)

    def test_reads_appended_lines_and_advances_offset(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            self._write(path, "one\ntwo\n")
            lines, offset = watch_update.read_since(path, 0)
            self.assertEqual(lines, ["one", "two"])
            self.assertEqual(offset, os.path.getsize(path))

            self._write(path, "three\n", mode="a")
            lines, offset2 = watch_update.read_since(path, offset)
            self.assertEqual(lines, ["three"])
            self.assertEqual(offset2, os.path.getsize(path))
            self.assertGreater(offset2, offset)

    def test_returns_nothing_when_no_new_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            self._write(path, "one\n")
            lines, offset = watch_update.read_since(path, 0)
            self.assertEqual(watch_update.read_since(path, offset), ([], offset))
            self.assertEqual(lines, ["one"])

    def test_rotated_log_restarts_from_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            self._write(path, "fresh\n")
            # An offset past EOF means the log was truncated/rotated.
            lines, offset = watch_update.read_since(path, 9999)
            self.assertEqual(lines, ["fresh"])
            self.assertEqual(offset, os.path.getsize(path))

    def test_missing_log_returns_offset_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "missing.log")
            self.assertEqual(watch_update.read_since(path, 42), ([], 42))

    def test_unterminated_final_line_is_held_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            self._write(path, "abcdef")
            self.assertEqual(watch_update.read_since(path, 3), ([], 3))

            self._write(path, "\n", mode="a")
            lines, offset = watch_update.read_since(path, 3)
            self.assertEqual(lines, ["def"])
            self.assertEqual(offset, 7)

    def test_complete_lines_advance_past_partial_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            self._write(path, "one\ntwo")
            lines, offset = watch_update.read_since(path, 0)
            self.assertEqual(lines, ["one"])
            self.assertEqual(offset, 4)

            self._write(path, "\nthree\n", mode="a")
            lines, offset = watch_update.read_since(path, offset)
            self.assertEqual(lines, ["two", "three"])
            self.assertEqual(offset, os.path.getsize(path))

    def test_verdict_split_across_reads_matches_on_second_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "app.log")
            half = len(UPDATE_LINE) // 2
            self._write(path, UPDATE_LINE[:half])
            lines, offset = watch_update.read_since(path, 0)
            self.assertEqual(lines, [])
            self.assertEqual(offset, 0)

            self._write(path, UPDATE_LINE[half:] + "\n", mode="a")
            lines, offset = watch_update.read_since(path, offset)
            self.assertEqual(watch_update.classify(lines), "update")
            self.assertEqual(offset, os.path.getsize(path))


class BootWindowTests(unittest.TestCase):
    """Phase-1 precedence spans chunks: a non-final none must not win."""

    def _poll(self, chunks, *, alive=True, boot_seconds=150, poll_seconds=4):
        state = {"now": 1000.0, "reads": 0, "remaining": list(chunks)}

        def read_chunk():
            state["reads"] += 1
            return state["remaining"].pop(0) if state["remaining"] else []

        def sleep_fn(seconds):
            state["now"] += seconds

        verdict, closed = watch_update.poll_boot_window(
            read_chunk=read_chunk,
            has_pids=lambda: alive,
            sleep_fn=sleep_fn,
            clock_fn=lambda: state["now"],
            poll_seconds=poll_seconds,
            boot_seconds=boot_seconds,
        )
        return verdict, closed, state

    def test_none_then_found_in_later_chunk_is_update(self):
        verdict, closed, state = self._poll([[NO_UPDATE_LINE], [UPDATE_LINE]])
        self.assertEqual(verdict, "update")
        self.assertFalse(closed)
        self.assertEqual(state["reads"], 2)

    def test_update_beats_none_in_later_chunk_within_window(self):
        verdict, closed, _ = self._poll(
            [[NO_UPDATE_LINE], [], [UPDATE_LINE]], boot_seconds=60
        )
        self.assertEqual(verdict, "update")
        self.assertFalse(closed)

    def test_none_only_window_expires_as_none(self):
        verdict, closed, state = self._poll(
            [[NO_UPDATE_LINE]] * 40, boot_seconds=20, poll_seconds=4
        )
        self.assertEqual(verdict, "none")
        self.assertFalse(closed)
        self.assertGreater(state["reads"], 1)

    def test_update_first_chunk_returns_immediately(self):
        verdict, closed, state = self._poll([[UPDATE_LINE]], boot_seconds=150)
        self.assertEqual(verdict, "update")
        self.assertFalse(closed)
        self.assertEqual(state["reads"], 1)

    def test_app_closed_before_any_verdict(self):
        verdict, closed, _ = self._poll([[]], alive=False)
        self.assertIsNone(verdict)
        self.assertTrue(closed)

    def test_app_closed_after_none_keeps_none_and_marks_closed(self):
        calls = {"reads": 0}

        def read_chunk():
            calls["reads"] += 1
            return [NO_UPDATE_LINE] if calls["reads"] == 1 else []

        verdict, closed = watch_update.poll_boot_window(
            read_chunk=read_chunk,
            has_pids=lambda: calls["reads"] < 2,
            sleep_fn=lambda seconds: None,
            clock_fn=lambda: 1000.0,
            poll_seconds=4,
            boot_seconds=150,
        )
        self.assertEqual(verdict, "none")
        self.assertTrue(closed)

    def test_no_verdict_window_expires_undecided(self):
        verdict, closed, _ = self._poll([[]] * 40, boot_seconds=12, poll_seconds=4)
        self.assertIsNone(verdict)
        self.assertFalse(closed)


class SingletonLockTests(unittest.TestCase):
    def test_second_instance_lock_is_refused_until_released(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, "build", ".update-watch.lock")
            first = watch_update.acquire_singleton_lock(lock)
            self.assertIsNotNone(first)
            try:
                self.assertIsNone(watch_update.acquire_singleton_lock(lock))
            finally:
                watch_update.release_singleton_lock(first)
            third = watch_update.acquire_singleton_lock(lock)
            self.assertIsNotNone(third)
            watch_update.release_singleton_lock(third)

    def test_stale_lock_from_dead_pid_is_reclaimed(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, ".update-watch.lock")
            os.makedirs(os.path.dirname(lock), exist_ok=True)
            with open(lock, "w", encoding="utf-8") as fh:
                fh.write("999999999\n")
            acquired = watch_update.acquire_singleton_lock(lock)
            self.assertIsNotNone(acquired)
            watch_update.release_singleton_lock(acquired)

    def test_lock_content_records_pid_and_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, ".update-watch.lock")
            acquired = watch_update.acquire_singleton_lock(lock, mode="proxy")
            self.assertIsNotNone(acquired)
            try:
                pid, mode = watch_update.read_watch_lock(lock)
                self.assertEqual(pid, os.getpid())
                self.assertEqual(mode, "proxy")
            finally:
                watch_update.release_singleton_lock(acquired)

    def test_default_lock_is_at_blitznoads_root_not_build_dir(self):
        self.assertEqual(
            watch_update.WATCH_LOCK,
            os.path.join(os.path.dirname(watch_update.ROOT), ".update-watch.lock"),
        )
        self.assertEqual(
            watch_update.LEGACY_WATCH_LOCK,
            os.path.join(watch_update.ROOT, "build", ".update-watch.lock"),
        )

    def _start_holder(self, tmp, lock, mode):
        holder_script = os.path.join(tmp, "holder.py")
        with open(holder_script, "w", encoding="utf-8") as fh:
            fh.write(
                "import os, sys, time\n"
                "sys.path.insert(0, %r)\n"
                "import watch_update\n"
                "lock = watch_update.acquire_singleton_lock(sys.argv[1], mode=sys.argv[2])\n"
                "assert lock is not None\n"
                "open(sys.argv[3], 'w').write('ready')\n"
                "time.sleep(60)\n" % os.path.join(ROOT, "scripts")
            )
        ready = os.path.join(tmp, "ready.txt")
        proc = mock.Mock()
        import subprocess as _sp
        proc = _sp.Popen(
            [sys.executable, holder_script, lock, mode, ready],
            stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
            # Own process group: kill signals aimed at the holder must not
            # surface as console control events in this test process.
            creationflags=getattr(_sp, "CREATE_NEW_PROCESS_GROUP", 0),
        )
        deadline = 10.0
        import time as _time
        start = _time.monotonic()
        while _time.monotonic() - start < deadline:
            if os.path.exists(ready):
                break
            if proc.poll() is not None:
                break
            _time.sleep(0.05)
        self.assertTrue(os.path.exists(ready), "holder did not take the lock")
        return proc

    def test_same_mode_second_instance_refused_cross_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, ".update-watch.lock")
            holder = self._start_holder(tmp, lock, "proxy")
            try:
                pid, mode = watch_update.read_watch_lock(lock)
                self.assertEqual(pid, holder.pid)
                self.assertEqual(mode, "proxy")
                self.assertIsNone(
                    watch_update.acquire_singleton_lock(lock, mode="proxy")
                )
                self.assertIsNone(holder.poll())
            finally:
                if holder.poll() is None:
                    holder.kill()
                    holder.wait(timeout=10)

    def test_different_mode_takes_over_cross_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, ".update-watch.lock")
            holder = self._start_holder(tmp, lock, "proxy")
            acquired = None
            try:
                acquired = watch_update.acquire_singleton_lock(lock, mode="pac")
                self.assertIsNotNone(acquired)
                holder.wait(timeout=10)
                self.assertIsNotNone(holder.poll())
                pid, mode = watch_update.read_watch_lock(lock)
                self.assertEqual(pid, os.getpid())
                self.assertEqual(mode, "pac")
            finally:
                if acquired is not None:
                    watch_update.release_singleton_lock(acquired)
                if holder.poll() is None:
                    holder.kill()
                    holder.wait(timeout=10)

    def test_main_second_instance_exits_zero_without_running_impl(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, ".update-watch.lock")
            held = watch_update.acquire_singleton_lock(lock)
            self.assertIsNotNone(held)
            try:
                with mock.patch.object(watch_update, "WATCH_LOCK", lock), \
                        mock.patch.object(watch_update, "_main_impl") as impl:
                    self.assertEqual(watch_update.main(), 0)
                    impl.assert_not_called()
            finally:
                watch_update.release_singleton_lock(held)


class NoneVerdictFallbackTests(unittest.TestCase):
    def test_none_verdict_enters_session_watch(self):
        with tempfile.TemporaryDirectory() as tmp:
            watch_log = os.path.join(tmp, "update-watch.log")
            asar = os.path.join(tmp, "app.asar")
            app_log = os.path.join(tmp, "app.log")
            for path in (asar, app_log):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write("")
            argv = [
                "watch_update.py", "--asar", asar, "--log", app_log,
                "--session", "--session-max-polls", "1",
            ]
            with mock.patch.object(watch_update, "WATCH_LOG", watch_log), \
                    mock.patch.object(watch_update, "WATCH_LOCK", os.path.join(tmp, "watch.lock")), \
                    mock.patch.object(watch_update, "installed_version", return_value="1.0.0"), \
                    mock.patch.object(watch_update, "poll_boot_window", return_value=(None, False)), \
                    mock.patch.object(watch_update, "session_watch", return_value="timeout") as session_watch, \
                    mock.patch.object(sys, "argv", argv):
                rc = watch_update.main()
            self.assertEqual(rc, 0)
            session_watch.assert_called_once()
            kwargs = session_watch.call_args.kwargs
            self.assertEqual(kwargs["started_version"], "1.0.0")
            self.assertEqual(kwargs["max_polls"], 1)


class BootRestartTests(unittest.TestCase):
    def _run_boot(self, tmp, sync_result):
        watch_log = os.path.join(tmp, "update-watch.log")
        asar = os.path.join(tmp, "app.asar")
        app_log = os.path.join(tmp, "app.log")
        for path in (asar, app_log):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("")
        argv = ["watch_update.py", "--asar", asar, "--log", app_log]
        calls = []

        def record(name, value=True):
            def inner(*args, **kwargs):
                calls.append(name)
                return value

            return inner

        with mock.patch.object(watch_update, "WATCH_LOG", watch_log), \
                mock.patch.object(watch_update, "installed_version",
                                  side_effect=["1.0.0", "1.1.0"]), \
                mock.patch.object(watch_update, "poll_boot_window",
                                  return_value=("update", False)), \
                mock.patch.object(watch_update, "sync_pac",
                                  lambda: (calls.append("sync"), sync_result)[1]), \
                mock.patch.object(watch_update, "stop_blitz", record("stop")), \
                mock.patch.object(watch_update, "clear_cache", record("clear")), \
                mock.patch.object(watch_update, "restart_blitz", record("restart")), \
                mock.patch.object(watch_update, "blitz_pids", return_value=[123]), \
                mock.patch.object(watch_update.time, "sleep", lambda seconds: None), \
                mock.patch.object(sys, "argv", argv):
            rc = watch_update._main_impl()
        return rc, calls

    def test_sync_failure_defers_without_stop_clear_or_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, calls = self._run_boot(tmp, sync_result=False)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, ["sync"])

    def test_restart_order_is_sync_stop_clear_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            rc, calls = self._run_boot(tmp, sync_result=True)
        self.assertEqual(rc, 0)
        self.assertEqual(calls, ["sync", "stop", "clear", "restart"])


class StopBlitzTests(unittest.TestCase):
    def test_taskkill_failures_are_logged_and_do_not_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            watch_log = os.path.join(tmp, "update-watch.log")
            failure = watch_update.subprocess.TimeoutExpired(cmd="taskkill", timeout=60)
            with mock.patch.object(watch_update, "WATCH_LOG", watch_log), \
                    mock.patch.object(watch_update.subprocess, "run", side_effect=failure), \
                    mock.patch.object(watch_update, "blitz_pids", return_value=[]):
                watch_update.stop_blitz()
            with open(watch_log, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("continuing", text)


class DefaultPathTests(unittest.TestCase):
    def test_missing_env_is_absolute_and_not_found(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("LOCALAPPDATA", None)
            os.environ.pop("APPDATA", None)
            asar = watch_update.default_asar_path()
            exe = watch_update.default_exe_path()
            app_log = watch_update.default_app_log_path()
        for path in (asar, exe, app_log):
            self.assertTrue(os.path.isabs(path))
            self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
