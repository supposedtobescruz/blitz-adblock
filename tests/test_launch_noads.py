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
        self.assertIn("Get-Process -Name Blitz, BlitzReal", source)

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


if __name__ == "__main__":
    unittest.main()
