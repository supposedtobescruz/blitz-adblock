"""Hermetic tests for scripts/hosts_apply.ps1 and scripts/hosts_revert.ps1 (PowerShell 5.1).

Every test uses -HostsPath with a temp file, so the real system hosts file is never
touched and the scripts run without elevation. Child processes get a 60 second
timeout each, matching the rest of the PowerShell-backed tests.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
APPLY = os.path.join(SCRIPTS, "hosts_apply.ps1")
REVERT = os.path.join(SCRIPTS, "hosts_revert.ps1")
POWERSHELL = shutil.which("powershell")

BOM = b"\xef\xbb\xbf"
BEGIN = "# BEGIN BLITZ NOADS"
END = "# END BLITZ NOADS"

# Fixture with a unicode comment, user entries on both sides of a comment that
# merely *contains* the BEGIN marker text, and CRLF line endings.
USER_HOSTS = (
    "# Blitz test hosts - café münchen\r\n"
    "127.0.0.1 localhost\r\n"
    "# prose mentioning # BEGIN BLITZ NOADS without being a marker\r\n"
    "192.168.1.10 printer.lan\r\n"
    "10.0.0.5 server.lan\r\n"
)

DOMAINS = (
    "# a comment line is not a host entry\n"
    "127.0.0.1\n"
    "localhost\n"
    "example.com\n"
    "sub.example.org\n"
    "www.already.example\n"
    "not a domain\n"
)


def _write_bytes(path: str, data: bytes) -> None:
    with open(path, "wb") as fh:
        fh.write(data)


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


@unittest.skipUnless(POWERSHELL, "powershell not found")
class HostsScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.base = os.path.join(self.tmp, "base")
        self.hosts = os.path.join(self.tmp, "hosts")
        self.domains = os.path.join(self.tmp, "domains.txt")
        _write_bytes(self.hosts, BOM + USER_HOSTS.encode("utf-8"))
        _write_bytes(self.domains, DOMAINS.encode("ascii"))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, script: str, *extra: str) -> subprocess.CompletedProcess:
        args = [
            POWERSHELL,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            script,
            "-Base",
            self.base,
            "-HostsPath",
            self.hosts,
        ]
        args.extend(extra)
        return subprocess.run(
            args, capture_output=True, text=True, timeout=60
        )

    def _apply(self) -> subprocess.CompletedProcess:
        return self._run(APPLY, "-DomainsFile", self.domains)

    def _revert(self) -> subprocess.CompletedProcess:
        return self._run(REVERT)

    def _hosts_text(self) -> str:
        data = _read_bytes(self.hosts)
        self.assertTrue(data.startswith(BOM), "UTF-8 BOM was dropped")
        return data[len(BOM):].decode("utf-8")

    def _backups(self) -> list[str]:
        return sorted(glob.glob(os.path.join(self.base, "hosts-backup-*-*.txt")))

    def test_apply_then_revert_roundtrips_user_lines_and_unicode(self) -> None:
        original = _read_bytes(self.hosts)

        applied = self._apply()
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        applied_text = self._hosts_text()

        # The unanchored marker-lookalike comment must not open a block that eats
        # everything after it, and the unicode comment must survive.
        self.assertTrue(applied_text.startswith(USER_HOSTS))
        self.assertIn("café münchen", applied_text)
        self.assertIn("192.168.1.10 printer.lan", applied_text)
        self.assertIn("10.0.0.5 server.lan", applied_text)
        self.assertIn("0.0.0.0 example.com", applied_text)
        self.assertTrue(applied_text.rstrip("\r\n").endswith(END))

        reverted = self._revert()
        self.assertEqual(reverted.returncode, 0, reverted.stdout + reverted.stderr)
        self.assertEqual(_read_bytes(self.hosts), original)
        self.assertEqual(self._hosts_text(), USER_HOSTS)

        lines = self._hosts_text().splitlines()
        self.assertIn(
            "# prose mentioning # BEGIN BLITZ NOADS without being a marker", lines
        )
        self.assertFalse(any(line.startswith(BEGIN) for line in lines))
        self.assertFalse(any(line.startswith(END) for line in lines))

    def test_apply_skips_comments_ip_literals_and_localhost(self) -> None:
        applied = self._apply()
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        text = self._hosts_text()

        self.assertIn("0.0.0.0 example.com", text)
        self.assertIn("0.0.0.0 www.example.com", text)
        self.assertIn("0.0.0.0 sub.example.org", text)
        self.assertIn("0.0.0.0 www.sub.example.org", text)
        # Already-www entries are written once, without a www.www. doubling.
        self.assertIn("0.0.0.0 www.already.example", text)
        self.assertNotIn("www.www.", text)

        self.assertNotIn("0.0.0.0 #", text)
        self.assertNotIn("0.0.0.0 127.0.0.1", text)
        self.assertNotIn("0.0.0.0 localhost", text)
        self.assertNotIn("0.0.0.0 not a domain", text)

    def test_begin_without_end_aborts_apply_and_revert(self) -> None:
        fixture = (
            "127.0.0.1 localhost\r\n"
            + BEGIN
            + "\r\n0.0.0.0 dangling.example\r\n"
        )
        _write_bytes(self.hosts, fixture.encode("ascii"))
        snapshot = _read_bytes(self.hosts)

        applied = self._apply()
        self.assertNotEqual(applied.returncode, 0, "apply must abort on dangling BEGIN")
        self.assertEqual(_read_bytes(self.hosts), snapshot)

        reverted = self._revert()
        self.assertNotEqual(
            reverted.returncode, 0, "revert must abort on dangling BEGIN"
        )
        self.assertEqual(_read_bytes(self.hosts), snapshot)

    def test_revert_takes_backup_before_writing(self) -> None:
        applied = self._apply()
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertEqual(len(self._backups()), 1)
        applied_bytes = _read_bytes(self.hosts)

        reverted = self._revert()
        self.assertEqual(reverted.returncode, 0, reverted.stdout + reverted.stderr)

        backups = self._backups()
        self.assertEqual(len(backups), 2)
        revert_backup = [p for p in backups if _read_bytes(p) == applied_bytes]
        self.assertEqual(len(revert_backup), 1, "revert backup must hold pre-write bytes")

    def test_apply_backup_names_stay_unique_within_same_second(self) -> None:
        first = self._apply()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        second = self._apply()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        backups = self._backups()
        self.assertEqual(len(backups), 2, backups)

    def test_revert_without_block_is_a_noop(self) -> None:
        original = _read_bytes(self.hosts)
        reverted = self._revert()
        self.assertEqual(reverted.returncode, 0, reverted.stdout + reverted.stderr)
        self.assertIn("no managed block found", reverted.stdout)
        self.assertEqual(_read_bytes(self.hosts), original)
        self.assertEqual(self._backups(), [])

    def test_ansi_hosts_file_roundtrips_without_bom(self) -> None:
        text = "127.0.0.1 localhost\r\n# café münchen\r\n"
        original = text.encode("mbcs")
        _write_bytes(self.hosts, original)

        applied = self._apply()
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue(_read_bytes(self.hosts).startswith(original))

        reverted = self._revert()
        self.assertEqual(reverted.returncode, 0, reverted.stdout + reverted.stderr)
        self.assertEqual(_read_bytes(self.hosts), original)

    def test_utf16le_hosts_roundtrip(self) -> None:
        original = b"\xff\xfe" + USER_HOSTS.encode("utf-16-le")
        _write_bytes(self.hosts, original)
        applied = self._apply()
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        data = _read_bytes(self.hosts)
        self.assertTrue(data.startswith(b"\xff\xfe"), "UTF-16LE BOM was dropped")
        text = data[2:].decode("utf-16-le")
        self.assertTrue(text.startswith(USER_HOSTS))
        self.assertIn(BEGIN, text)
        self.assertIn("café münchen", text)
        reverted = self._revert()
        self.assertEqual(reverted.returncode, 0, reverted.stdout + reverted.stderr)
        self.assertEqual(_read_bytes(self.hosts), original)

    def test_apply_with_no_valid_domains_aborts_byte_identical(self) -> None:
        _write_bytes(
            self.domains,
            b"# only invalid entries\n127.0.0.1\nlocalhost\nnot a domain\n",
        )
        snapshot = _read_bytes(self.hosts)
        applied = self._apply()
        self.assertNotEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertEqual(_read_bytes(self.hosts), snapshot)
        self.assertEqual(self._backups(), [])

    def _seed_aged_backups(self, count: int) -> list[str]:
        import time as _time

        os.makedirs(self.base, exist_ok=True)
        paths = []
        now = _time.time()
        for i in range(count):
            path = os.path.join(
                self.base, "hosts-backup-20200101-0000%02d-old%d.txt" % (i, i)
            )
            _write_bytes(path, b"aged backup %d" % i)
            stamp = now - (count - i) * 86400
            os.utime(path, (stamp, stamp))
            paths.append(path)
        return paths

    def test_apply_prunes_backups_keeping_newest_five(self) -> None:
        seeded = self._seed_aged_backups(7)
        applied = self._apply()
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        remaining = self._backups()
        self.assertEqual(len(remaining), 5, remaining)
        # Newest four seeded dummies plus the fresh backup survive; the three
        # oldest seeded files (by mtime) are pruned.
        for path in seeded[:3]:
            self.assertFalse(os.path.exists(path), path)
        for path in seeded[3:]:
            self.assertTrue(os.path.exists(path), path)

    def test_revert_prunes_backups_keeping_newest_five(self) -> None:
        applied = self._apply()
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self._seed_aged_backups(7)
        reverted = self._revert()
        self.assertEqual(reverted.returncode, 0, reverted.stdout + reverted.stderr)
        self.assertEqual(len(self._backups()), 5)

    def test_mixed_endings_and_missing_final_newline_preserved(self) -> None:
        mixed = (
            "# first line\n"
            "127.0.0.1 localhost\r\n"
            "192.168.1.10 printer.lan\r"
            "10.0.0.5 server.lan"
        )
        _write_bytes(self.hosts, BOM + mixed.encode("utf-8"))

        applied = self._apply()
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        text = self._hosts_text()
        # Every kept user line survives byte for byte as a prefix.
        self.assertTrue(text.startswith(mixed + "\n"), repr(text[:len(mixed) + 10]))
        self.assertIn("127.0.0.1 localhost\r\n", text)
        self.assertIn("192.168.1.10 printer.lan\r", text)

        reverted = self._revert()
        self.assertEqual(reverted.returncode, 0, reverted.stdout + reverted.stderr)
        reverted_text = self._hosts_text()
        self.assertIn("127.0.0.1 localhost\r\n", reverted_text)
        self.assertIn("192.168.1.10 printer.lan\r", reverted_text)
        self.assertTrue(reverted_text.endswith("10.0.0.5 server.lan\n"), repr(reverted_text[-30:]))

    def test_mixed_endings_roundtrip_when_fully_terminated(self) -> None:
        mixed = (
            "# first line\n"
            "127.0.0.1 localhost\r\n"
            "192.168.1.10 printer.lan\r"
            "10.0.0.5 server.lan\n"
        )
        _write_bytes(self.hosts, BOM + mixed.encode("utf-8"))
        applied = self._apply()
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        self.assertTrue(self._hosts_text().startswith(mixed))
        reverted = self._revert()
        self.assertEqual(reverted.returncode, 0, reverted.stdout + reverted.stderr)
        self.assertEqual(self._hosts_text(), mixed)

    def test_domain_normalize_lowercase_trailing_dot_and_dedupe(self) -> None:
        _write_bytes(
            self.domains,
            b"Example.COM.\nexample.com\nEXAMPLE.COM\nsub.Example.Org.\n",
        )
        applied = self._apply()
        self.assertEqual(applied.returncode, 0, applied.stdout + applied.stderr)
        text = self._hosts_text()
        self.assertEqual(text.count("0.0.0.0 example.com"), 1)
        self.assertEqual(text.count("0.0.0.0 www.example.com"), 1)
        self.assertIn("0.0.0.0 sub.example.org", text)
        self.assertNotIn("Example.COM", text)
        self.assertNotIn("example.com.\r", text)
        self.assertNotIn("0.0.0.0 example.com.\n", text)

    def test_touched_scripts_parse_without_errors(self) -> None:
        script = os.path.join(self.tmp, "parse.ps1")
        quoted = ", ".join(
            "'" + path.replace("'", "''") + "'" for path in (APPLY, REVERT)
        )
        body = (
            "$bad = 0\n"
            "foreach ($p in @(" + quoted + ")) {\n"
            "  $tokens = $null; $errors = $null\n"
            "  [void][System.Management.Automation.Language.Parser]::ParseFile("
            "$p, [ref]$tokens, [ref]$errors)\n"
            "  foreach ($e in $errors) { Write-Output ('PARSE:' + $e.Message); $bad++ }\n"
            "}\n"
            "Write-Output ('ERRORS:' + $bad)\n"
        )
        with open(script, "w", encoding="ascii") as fh:
            fh.write(body)
        result = subprocess.run(
            [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ERRORS:0", result.stdout)


if __name__ == "__main__":
    unittest.main()
