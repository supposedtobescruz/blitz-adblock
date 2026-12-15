"""Hermetic tests for the helper functions in scripts/launch_noads.ps1.

The launcher itself must not run here: it starts Blitz, kills processes and
shows dialogs. Instead the two pure helpers (``ConvertTo-QuotedArgument`` and
``Test-CommandLineHasProxySwitch``) are extracted from the source text with a
regex and dot-sourced in a throwaway snippet. A separate test parses the whole
script to catch syntax errors.

Live launcher behaviour is not exercised by design.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LAUNCHER = os.path.join(ROOT, "scripts", "launch_noads.ps1")
PYTHON_RESOLVE = os.path.join(ROOT, "scripts", "python_resolve.ps1")
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _read_launcher() -> str:
    with open(LAUNCHER, encoding="utf-8") as fh:
        return fh.read()


def extract_function(source: str, name: str) -> str:
    """Return the source of a top-level PowerShell function (closing } at col 0)."""
    pattern = re.compile(
        r"^function\s+" + re.escape(name) + r"\b.*?^}",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(source)
    if not match:
        raise AssertionError("function %s not found in %s" % (name, LAUNCHER))
    return match.group(0)


def _run_snippet(tmp: str, lines: list[str]) -> subprocess.CompletedProcess:
    script = os.path.join(tmp, "snippet.ps1")
    with open(script, "w", encoding="ascii") as fh:
        fh.write("\n".join(lines) + "\n")
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
        capture_output=True,
        text=True,
        timeout=60,
    )


def _output_line(stdout: str, prefix: str) -> str:
    for line in stdout.splitlines():
        if line.startswith(prefix):
            return line[len(prefix):]
    raise AssertionError("no %s line in output: %r" % (prefix, stdout))


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
class QuotedArgumentTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.source = _read_launcher()
        self.function = extract_function(self.source, "ConvertTo-QuotedArgument")

    def tearDown(self):
        self._tmp.cleanup()

    def _quote(self, value: str) -> str:
        result = _run_snippet(
            self.tmp,
            [
                self.function,
                "$r = ConvertTo-QuotedArgument " + _ps_quote(value),
                "Write-Output ('RESULT:' + $r)",
            ],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return _output_line(result.stdout, "RESULT:")

    def test_plain_path_is_wrapped_in_quotes(self):
        self.assertEqual(
            self._quote(r"C:\repo\blitz-adblock\scripts\watch_update.py"),
            r'"C:\repo\blitz-adblock\scripts\watch_update.py"',
        )

    def test_path_with_spaces_stays_one_argument(self):
        self.assertEqual(
            self._quote(r"C:\Program Files\Blitz\watch_update.py"),
            r'"C:\Program Files\Blitz\watch_update.py"',
        )

    def test_trailing_backslash_is_doubled_before_closing_quote(self):
        # CommandLineToArgvW turns a single trailing backslash before the
        # closing quote into a literal quote; it must be doubled.
        self.assertEqual(
            self._quote("C:\\Program Files\\Blitz\\"),
            '"C:\\Program Files\\Blitz\\\\"',
        )

    def test_embedded_quote_is_escaped(self):
        self.assertEqual(self._quote('C:\\a"b\\'), r'"C:\a\"b\\"')

    def test_empty_value_is_empty_quoted_argument(self):
        self.assertEqual(self._quote(""), '""')


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
class ProxySwitchDetectionTests(unittest.TestCase):
    CASES = [
        (
            '--proxy-pac-url="data:application/x-ns-proxy-autoconfig,abc" --disable-quic',
            "proxy-pac-url",
            True,
        ),
        (
            "--proxy-pac-url=data:application/x-ns-proxy-autoconfig,abc",
            "proxy-pac-url",
            True,
        ),
        ('--proxy-pac-url="" --disable-quic', "proxy-pac-url", False),
        ("--proxy-pac-url= --disable-quic", "proxy-pac-url", False),
        ("--proxy-pac-url --disable-quic", "proxy-pac-url", False),
        ("--proxy-pac-url-old=data:abc", "proxy-pac-url", False),
        ("--disable-quic", "proxy-pac-url", False),
        ('--PROXY-PAC-URL="data:abc"', "proxy-pac-url", True),
        ("--proxy-server=127.0.0.1:1234 --disable-quic", "proxy-server", True),
        ("--proxy-server=127.0.0.1:1234", "proxy-pac-url", False),
        ("--proxy-server=", "proxy-server", False),
        ('--proxy-server=""', "proxy-server", False),
        ("", "proxy-pac-url", False),
    ]

    def test_fixture_command_lines(self):
        source = _read_launcher()
        function = extract_function(source, "Test-CommandLineHasProxySwitch")
        with tempfile.TemporaryDirectory() as tmp:
            for command_line, switch, expected in self.CASES:
                with self.subTest(command_line=command_line, switch=switch):
                    result = _run_snippet(
                        tmp,
                        [
                            function,
                            "$r = Test-CommandLineHasProxySwitch " + _ps_quote(command_line) +
                            " " + _ps_quote(switch),
                            "Write-Output ('RESULT:' + $r)",
                        ],
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        _output_line(result.stdout, "RESULT:"),
                        "True" if expected else "False",
                    )


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
class PacUrlValidationTests(unittest.TestCase):
    CASES = [
        ("data:application/x-ns-proxy-autoconfig,abc", True),
        ('data:application/x-ns-proxy-autoconfig,abc" --evil', False),
        ("data:application/x-ns-proxy-autoconfig,abc\n--evil", False),
        ("data:application/x-ns-proxy-autoconfig,abc\r--evil", False),
        ("data:application/x-ns-proxy-autoconfig,abc def", False),
        ("data:application/x-ns-proxy-autoconfig,abc\tdef", False),
        ("", False),
        ("data:application/x-ns-proxy-autoconfig," + "a" * 30000, False),
        ("http://127.0.0.1:1234/proxy.pac", False),
        ("https://example.com/proxy.pac", False),
        ("http://127.0.0.1@evil.example/proxy.pac", False),
        ("http://example.com/proxy.pac", False),
        ("ftp://example.com/proxy.pac", False),
        ("--proxy-pac-url=data:...", False),
    ]

    def test_fixture_urls(self):
        source = _read_launcher()
        function = extract_function(source, "Test-PacUrl")
        with tempfile.TemporaryDirectory() as tmp:
            for url, expected in self.CASES:
                with self.subTest(url=url[:60]):
                    result = _run_snippet(
                        tmp,
                        [
                            function,
                            "$r = Test-PacUrl " + _ps_quote(url),
                            "Write-Output ('RESULT:' + $r)",
                        ],
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(
                        _output_line(result.stdout, "RESULT:"),
                        "True" if expected else "False",
                    )


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
class MultiInstancePacDecisionTests(unittest.TestCase):
    """Two coexisting mains: any PAC-less/stale instance needs the restart."""

    def test_any_pacless_or_stale_instance_needs_restart(self):
        source = _read_launcher()
        switch_fn = extract_function(source, "Test-CommandLineHasProxySwitch")
        value_fn = extract_function(source, "Get-ProxyPacUrlFromCommandLine")
        decision_fn = extract_function(source, "Test-BlitzInstancesNeedPacRestart")
        curr_url = "data:application/x-ns-proxy-autoconfig,abc"
        pac_line = (
            "'--proxy-pac-url=\"data:application/x-ns-proxy-autoconfig,abc\""
            " --disable-quic'"
        )
        snippet = [
            switch_fn,
            value_fn,
            decision_fn,
            "$pacUrl = " + _ps_quote(curr_url),
            "$pacWritten = New-Object DateTime 2026, 6, 1, 0, 0, 0",
            # Oldest PAC'd and fresh at PAC time; youngest has no PAC at all.
            "$oldestPac = [pscustomobject]@{ ProcessId = 111; "
            "CommandLine = " + pac_line + "; "
            "CreationDate = New-Object DateTime 2026, 6, 2, 0, 0, 0 }",
            "$youngestPacless = [pscustomobject]@{ ProcessId = 222; "
            "CommandLine = '--disable-quic'; "
            "CreationDate = New-Object DateTime 2026, 6, 3, 0, 0, 0 }",
            "$youngestPac = [pscustomobject]@{ ProcessId = 223; "
            "CommandLine = " + pac_line + "; "
            "CreationDate = New-Object DateTime 2026, 6, 3, 0, 0, 0 }",
            # PAC'd but started before the current PAC file was written.
            "$stalePac = [pscustomobject]@{ ProcessId = 224; "
            "CommandLine = " + pac_line + "; "
            "CreationDate = New-Object DateTime 2026, 1, 1, 0, 0, 0 }",
            # Fresh but carrying a different PAC URL value than the current one.
            "$wrongPac = [pscustomobject]@{ ProcessId = 225; "
            "CommandLine = '--proxy-pac-url=\"data:application/x-ns-proxy-autoconfig,OTHER\" --disable-quic'; "
            "CreationDate = New-Object DateTime 2026, 6, 3, 0, 0, 0 }",
            # Fresh, matching URL as a bare (unquoted) token.
            "$barePac = [pscustomobject]@{ ProcessId = 226; "
            "CommandLine = '--proxy-pac-url=data:application/x-ns-proxy-autoconfig,abc --disable-quic'; "
            "CreationDate = New-Object DateTime 2026, 6, 3, 0, 0, 0 }",
            "Write-Output ('MIXED:' + (Test-BlitzInstancesNeedPacRestart "
            "@($oldestPac, $youngestPacless) $pacWritten $pacUrl))",
            "Write-Output ('ALLFRESH:' + (Test-BlitzInstancesNeedPacRestart "
            "@($oldestPac, $youngestPac) $pacWritten $pacUrl))",
            "Write-Output ('STALE:' + (Test-BlitzInstancesNeedPacRestart "
            "@($stalePac) $pacWritten $pacUrl))",
            "Write-Output ('NONE:' + (Test-BlitzInstancesNeedPacRestart "
            "@() $pacWritten $pacUrl))",
            "Write-Output ('WRONGURL:' + (Test-BlitzInstancesNeedPacRestart "
            "@($wrongPac) $pacWritten $pacUrl))",
            "Write-Output ('BAREURL:' + (Test-BlitzInstancesNeedPacRestart "
            "@($barePac) $pacWritten $pacUrl))",
            # Update applied this launch: a correctly-PAC'd stale instance is
            # kept, a PAC-less one still restarts.
            "Write-Output ('UPDSTALE:' + (Test-BlitzInstancesNeedPacRestart "
            "@($stalePac) $pacWritten $pacUrl $true))",
            "Write-Output ('UPDPACLESS:' + (Test-BlitzInstancesNeedPacRestart "
            "@($youngestPacless) $pacWritten $pacUrl $true))",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_snippet(tmp, snippet)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(_output_line(result.stdout, "MIXED:"), "True")
        self.assertEqual(_output_line(result.stdout, "ALLFRESH:"), "False")
        self.assertEqual(_output_line(result.stdout, "STALE:"), "True")
        self.assertEqual(_output_line(result.stdout, "NONE:"), "False")
        self.assertEqual(_output_line(result.stdout, "WRONGURL:"), "True")
        self.assertEqual(_output_line(result.stdout, "BAREURL:"), "False")
        self.assertEqual(_output_line(result.stdout, "UPDSTALE:"), "False")
        self.assertEqual(_output_line(result.stdout, "UPDPACLESS:"), "True")


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
class MultiInstanceProxyDecisionTests(unittest.TestCase):
    """Reuse requires a live local proxy on every instance."""

    def test_instance_live_proxy_check(self):
        import socket
        import threading

        source = _read_launcher()
        loopback_fn = extract_function(source, "Test-LoopbackPort")
        switch_fn = extract_function(source, "Test-CommandLineHasProxySwitch")
        identity_fn = extract_function(source, "Get-ProxyIdentityInfo")
        probe_fn = extract_function(source, "Test-ProxyIdentity")
        live_fn = extract_function(source, "Test-BlitzInstanceHasLiveProxy")
        nonce = "testnonce123"
        stop = threading.Event()

        identity_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        identity_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        identity_sock.bind(("127.0.0.1", 0))
        identity_sock.listen(8)
        identity_sock.settimeout(0.2)
        live_port = identity_sock.getsockname()[1]

        def serve_identity():
            while not stop.is_set():
                try:
                    conn, _addr = identity_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    conn.settimeout(3)
                    data = b""
                    while b"\r\n\r\n" not in data:
                        chunk = conn.recv(4096)
                        if not chunk:
                            break
                        data += chunk
                    match = re.search(br"X-BlitzNoAds-Nonce:\s*([^\r\n]+)", data, re.I)
                    echoed = match.group(1).decode("ascii") if match else "none"
                    conn.sendall(
                        ("HTTP/1.1 200 OK\r\nX-BlitzNoAds-Nonce: %s\r\n"
                         "Content-Length: 0\r\nConnection: close\r\n\r\n" % echoed
                         ).encode("ascii")
                    )
                except OSError:
                    pass
                finally:
                    conn.close()

        thread = threading.Thread(target=serve_identity, daemon=True)
        thread.start()

        plain_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        plain_sock.bind(("127.0.0.1", 0))
        plain_sock.listen(4)
        plain_port = plain_sock.getsockname()[1]

        try:
            with tempfile.TemporaryDirectory() as tmp:
                identity_file = os.path.join(tmp, "proxy-identity.txt")
                with open(identity_file, "w", encoding="ascii") as fh:
                    fh.write("%d %s\n" % (live_port, nonce))
                plain_identity = os.path.join(tmp, "plain-identity.txt")
                with open(plain_identity, "w", encoding="ascii") as fh:
                    fh.write("%d %s\n" % (plain_port, nonce))
                mismatch_identity = os.path.join(tmp, "mismatch.txt")
                with open(mismatch_identity, "w", encoding="ascii") as fh:
                    fh.write("%d %s\n" % (plain_port, nonce))
                snippet = [
                    loopback_fn,
                    switch_fn,
                    identity_fn,
                    probe_fn,
                    live_fn,
                    "$live = [pscustomobject]@{ ProcessId = 111; "
                    "CommandLine = " + _ps_quote("--proxy-server=127.0.0.1:%d --disable-quic" % live_port) + " }",
                    "$plain = [pscustomobject]@{ ProcessId = 222; "
                    "CommandLine = " + _ps_quote("--proxy-server=127.0.0.1:%d --disable-quic" % plain_port) + " }",
                    "$pacless = [pscustomobject]@{ ProcessId = 333; "
                    "CommandLine = '--disable-quic' }",
                    "Write-Output ('LIVE:' + (Test-BlitzInstanceHasLiveProxy $live " + _ps_quote(identity_file) + "))",
                    "Write-Output ('PLAIN:' + (Test-BlitzInstanceHasLiveProxy $plain " + _ps_quote(plain_identity) + "))",
                    "Write-Output ('MISMATCH:' + (Test-BlitzInstanceHasLiveProxy $live " + _ps_quote(mismatch_identity) + "))",
                    "Write-Output ('NOPROXY:' + (Test-BlitzInstanceHasLiveProxy $pacless " + _ps_quote(identity_file) + "))",
                    "Write-Output ('LEGACY:' + (Test-BlitzInstanceHasLiveProxy $live))",
                ]
                result = _run_snippet(tmp, snippet)
        finally:
            stop.set()
            identity_sock.close()
            plain_sock.close()
            thread.join(timeout=3)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(_output_line(result.stdout, "LIVE:"), "True")
        self.assertEqual(_output_line(result.stdout, "PLAIN:"), "False")
        self.assertEqual(_output_line(result.stdout, "MISMATCH:"), "False")
        self.assertEqual(_output_line(result.stdout, "NOPROXY:"), "False")
        self.assertEqual(_output_line(result.stdout, "LEGACY:"), "True")


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
class WatcherModeTakeoverTests(unittest.TestCase):
    """Launcher side: a live watcher in the other mode is stopped first."""

    def _call_helper(self, tmp, lock_path, desired_mode):
        source = _read_launcher()
        fn = extract_function(source, "Stop-WatcherWithDifferentMode")
        result = _run_snippet(
            tmp,
            [
                fn,
                "Stop-WatcherWithDifferentMode " + _ps_quote(lock_path) + " " + _ps_quote(desired_mode),
                "Write-Output 'DONE'",
            ],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("DONE", result.stdout)

    def _wait_dead(self, proc, timeout=15.0):
        import time as _time
        deadline = _time.monotonic() + timeout
        while _time.monotonic() < deadline:
            if proc.poll() is not None:
                return True
            _time.sleep(0.1)
        return False

    def test_different_mode_watcher_is_killed(self):
        with tempfile.TemporaryDirectory() as tmp:
            dummy = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"]
            )
            try:
                lock = os.path.join(tmp, ".update-watch.lock")
                with open(lock, "w", encoding="ascii") as fh:
                    fh.write("%d proxy\n" % dummy.pid)
                self._call_helper(tmp, lock, "pac")
                self.assertTrue(self._wait_dead(dummy), "proxy-mode watcher was not stopped")
            finally:
                if dummy.poll() is None:
                    dummy.kill()
                    dummy.wait(timeout=10)

    def test_same_mode_watcher_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            dummy = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(60)"]
            )
            try:
                lock = os.path.join(tmp, ".update-watch.lock")
                with open(lock, "w", encoding="ascii") as fh:
                    fh.write("%d proxy\n" % dummy.pid)
                self._call_helper(tmp, lock, "proxy")
                self.assertIsNone(dummy.poll())
            finally:
                if dummy.poll() is None:
                    dummy.kill()
                    dummy.wait(timeout=10)

    def test_stale_lock_is_a_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = os.path.join(tmp, ".update-watch.lock")
            with open(lock, "w", encoding="ascii") as fh:
                fh.write("999999999 proxy\n")
            self._call_helper(tmp, lock, "pac")


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
@unittest.skipUnless(
    os.path.basename(sys.executable).lower() == "python.exe",
    "a real python.exe is needed for the cache-acceptance test",
)
class PythonResolveCacheTests(unittest.TestCase):
    """A cached interpreter path is trusted only after validation."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.cache = os.path.join(self.tmp, "cache")
        os.makedirs(self.cache)

    def tearDown(self):
        self._tmp.cleanup()

    def _seed(self, content: str) -> None:
        with open(os.path.join(self.cache, "python-path.txt"), "w", encoding="utf-8") as fh:
            fh.write(content)

    def _resolve(self, content: str) -> str:
        self._seed(content)
        result = _run_snippet(
            self.tmp,
            [
                ". " + _ps_quote(PYTHON_RESOLVE),
                "$r = Get-BlitzPython -CacheDir " + _ps_quote(self.cache),
                "Write-Output ('RESULT:' + $r)",
            ],
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return _output_line(result.stdout, "RESULT:")

    def test_wrong_name_cache_is_rejected_and_path_used(self):
        # powershell.exe exists but is not a Python interpreter.
        resolved = self._resolve(POWERSHELL)
        self.assertTrue(resolved, "resolver found no real Python on PATH")
        self.assertNotIn("powershell", resolved.lower())
        self.assertEqual(os.path.basename(resolved).lower(), "python.exe")

    def test_correct_python_cache_is_accepted(self):
        resolved = self._resolve(sys.executable)
        self.assertEqual(
            os.path.normcase(resolved), os.path.normcase(sys.executable)
        )

    def test_only_first_line_of_a_multiline_cache_is_used(self):
        resolved = self._resolve(sys.executable + "\n" + POWERSHELL)
        self.assertEqual(
            os.path.normcase(resolved), os.path.normcase(sys.executable)
        )


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
class LauncherParserTests(unittest.TestCase):
    def test_launcher_parses_without_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_snippet(
                tmp,
                [
                    "$tokens = $null; $errors = $null",
                    "[void][System.Management.Automation.Language.Parser]::ParseFile("
                    + _ps_quote(LAUNCHER) + ", [ref]$tokens, [ref]$errors)",
                    "foreach ($e in $errors) { Write-Output ('PARSE:' + $e.Message) }",
                    "Write-Output ('ERRORS:' + $errors.Count)",
                ],
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(_output_line(result.stdout, "ERRORS:"), "0", result.stdout)


    def test_process_checks_cover_both_exe_names(self):
        # With IFEO the real app process is BlitzReal.exe.
        source = _read_launcher()
        self.assertIn("Name='Blitz.exe' OR Name='BlitzReal.exe'", source)

    def test_process_query_lists_all_mains_not_oldest_only(self):
        # Blitz.exe and BlitzReal.exe mains can coexist under IFEO; picking
        # only the oldest would judge (and kill) the wrong instance.
        source = _read_launcher()
        self.assertIn("function Get-BlitzMainProcessSet", source)
        self.assertNotIn("Select-Object -First 1", source)
        self.assertIn("function Close-BlitzMainProcessSet", source)
        self.assertIn("foreach ($target in $targets)", source)
        self.assertIn("Test-BlitzInstancesNeedPacRestart -Processes $running -PacWritten $pacWritten", source)
        self.assertIn("Test-BlitzInstanceHasLiveProxy $instance", source)

    def test_proxy_port_file_wiring(self):
        source = _read_launcher()
        self.assertIn("proxy-port.txt", source)
        self.assertIn("Set-Content -LiteralPath $proxyPortTmp", source)
        self.assertIn("Move-Item -LiteralPath $proxyPortTmp -Destination $proxyPortFile", source)
        self.assertIn("Remove-Item -LiteralPath $proxyPortFile", source)

    def test_update_download_validation_wiring(self):
        source = _read_launcher()
        self.assertIn("[System.IO.Path]::GetFileName([string]$parsed.asset_name)", source)
        self.assertIn("refusing update download from untrusted URL", source)
        self.assertIn("downloaded size mismatch", source)
        self.assertIn("does not match update tag", source)
        self.assertIn("[switch]$SkipUpdateCheck", source)


@unittest.skipUnless(POWERSHELL, "PowerShell not available")
class ShowConfirmDialogTests(unittest.TestCase):
    def test_returns_false_when_dialogs_disabled(self):
        source = _read_launcher()
        function = extract_function(source, "Show-ConfirmDialog")
        with tempfile.TemporaryDirectory() as tmp:
            result = _run_snippet(
                tmp,
                [
                    "$dialogEnabled = $false",
                    function,
                    "$r = Show-ConfirmDialog 'msg' 'title'",
                    "Write-Output ('RESULT:' + $r)",
                ],
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(_output_line(result.stdout, "RESULT:"), "False")


class UpdateCheckStaticTests(unittest.TestCase):
    """Static contract checks on the launcher text (no execution)."""

    def test_skip_update_check_param_exists(self):
        source = _read_launcher()
        self.assertIn("[switch]$SkipUpdateCheck", source)

    def test_update_check_guarded_by_dialog_and_python(self):
        source = _read_launcher()
        self.assertIn("$pythonPath -and -not $SkipUpdateCheck -and $dialogEnabled", source)
        self.assertIn("check_update.py", source)
        self.assertIn("--app-root $appRoot", source)

    def test_confirm_dialog_helper_exists(self):
        source = _read_launcher()
        self.assertIn("function Show-ConfirmDialog", source)
        self.assertIn("Show-ConfirmDialog $confirmMessage", source)

    def test_update_download_dot_boundary_and_sha256_wiring(self):
        source = _read_launcher()
        self.assertIn(".EndsWith('.github.com')", source)
        self.assertIn(".EndsWith('.githubusercontent.com')", source)
        self.assertIn("-eq 'github.com'", source)
        self.assertIn("-eq 'githubusercontent.com'", source)
        self.assertNotIn("*github.com", source.replace(".EndsWith('.github.com')", ""))
        self.assertNotIn("*githubusercontent.com", source)
        self.assertIn("SHA256SUMS.txt", source)
        self.assertIn("New-Object System.Uri($assetUri, 'SHA256SUMS.txt')", source)
        self.assertIn("Get-FileHash -LiteralPath $dest -Algorithm SHA256", source)
        self.assertIn("SHA256 mismatch", source)
        self.assertIn("could not fetch SHA256SUMS.txt", source)
        self.assertIn("no SHA256SUMS.txt entry", source)
        # Integrity verification must precede the RunAs install spawn.
        self.assertLess(
            source.index("SHA256 mismatch"), source.index("Start-Process $dest -Verb RunAs")
        )

    def test_cache_clear_marker_precheck_and_exitcode_wiring(self):
        source = _read_launcher()
        self.assertIn("$cacheClearMarker = Join-Path $buildDir '.cache-clear'", source)
        marker_check = source.index("(Test-Path -LiteralPath $cacheClearMarker)")
        clear_spawn = source.index("-File $clear 2>&1")
        self.assertLess(marker_check, clear_spawn)
        self.assertIn("$clearExit = $LASTEXITCODE", source)
        self.assertIn("if ($clearExit -ne 0)", source)
        self.assertIn("Show-WarningDialog ('Cache clear failed (exit '", source)

    def test_repair_throttle_stamp_and_exitcode_wiring(self):
        source = _read_launcher()
        self.assertIn(".repair-stamp.txt", source)
        self.assertIn("repair skipped (Blitz exe unchanged since last repair)", source)
        self.assertIn("$repairExit = $LASTEXITCODE", source)
        self.assertIn("LastWriteTimeUtc.Ticks", source)
        # Stamp is written only after a successful repair spawn.
        self.assertLess(
            source.index("$repairExit = $LASTEXITCODE"),
            source.index("Set-Content -LiteralPath $repairStampFile"),
        )

    def test_main_query_failure_is_unknown_not_none(self):
        source = _read_launcher()
        self.assertIn("-ErrorAction Stop", source)
        self.assertIn("could not query running Blitz processes", source)
        self.assertIn("$running = $null", source)
        self.assertIn("$null -ne $running", source)

    def test_update_applied_flag_threaded_to_restart_decision(self):
        source = _read_launcher()
        self.assertIn("$updateApplied = $false", source)
        self.assertIn("$updateApplied = $true", source)
        self.assertIn(
            "Test-BlitzInstancesNeedPacRestart -Processes $running -PacWritten $pacWritten -PacUrl $pacUrl -UpdateAppliedThisLaunch $updateApplied",
            source,
        )

    def test_watcher_lock_and_identity_probe_wiring(self):
        source = _read_launcher()
        self.assertIn(".update-watch.lock", source)
        self.assertIn("Stop-WatcherWithDifferentMode $watchLockPath 'proxy'", source)
        self.assertIn("Stop-WatcherWithDifferentMode $watchLockPath 'pac'", source)
        self.assertIn("proxy-identity.txt", source)
        self.assertIn("/blitznoads-identity", source)
        self.assertIn("Test-BlitzInstanceHasLiveProxy $instance $proxyIdentityFile", source)

    def test_proxy_mode_env_and_watcher_wiring(self):
        source = _read_launcher()
        self.assertIn("$env:BLITZ_NOADS_USE_PROXY -eq '1'", source)
        self.assertIn("$UseLocalProxy = $true", source)
        self.assertIn("--proxy-mode", source)


if __name__ == "__main__":
    unittest.main()
