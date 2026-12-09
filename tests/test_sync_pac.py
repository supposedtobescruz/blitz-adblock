"""Tests for sync_pac: asar version reading, digests and regeneration logic.

The asar fixtures are built from scratch with struct/json so no real Blitz
install is required.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import sync_pac  # noqa: E402


def build_asar(path: str, version: str, extra_files: dict | None = None) -> None:
    """Write a minimal asar archive containing package.json at the root."""
    package = json.dumps({"name": "blitz-test", "version": version}).encode("utf-8")
    header = {"files": {"package.json": {"offset": "0", "size": str(len(package))}}}
    if extra_files:
        header["files"].update(extra_files)
    raw = json.dumps(header).encode("utf-8")
    padding = (-len(raw)) % 4
    padded = raw + b"\0" * padding
    # asar layout: 4 size-of-header-size, 4 header size, 4 header string size,
    # 4 json length, then the padded JSON, then the file payloads.
    total = 8 + len(padded)
    prefix = struct.pack("<IIII", 4, total, total - 8, len(raw))
    with open(path, "wb") as fh:
        fh.write(prefix)
        fh.write(padded)
        fh.write(package)


class BlitzVersionTests(unittest.TestCase):
    def test_reads_version_from_package_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            asar = os.path.join(tmp, "app.asar")
            build_asar(asar, "3.0.35")
            self.assertEqual(sync_pac.blitz_version(asar), "3.0.35")

    def test_missing_package_json_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            asar = os.path.join(tmp, "app.asar")
            build_asar(asar, "1.0.0")
            # Rewrite the header to point at a different file only.
            raw = json.dumps({"files": {"main.js": {"offset": "0", "size": "1"}}}).encode()
            padded = raw + b"\0" * ((-len(raw)) % 4)
            total = 8 + len(padded)
            with open(asar, "wb") as fh:
                fh.write(struct.pack("<IIII", 4, total, total - 8, len(raw)))
                fh.write(padded)
                fh.write(b"x")
            with self.assertRaises(ValueError):
                sync_pac.blitz_version(asar)

    def test_missing_asar_raises_file_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                sync_pac.blitz_version(os.path.join(tmp, "nope.asar"))


class FileDigestTests(unittest.TestCase):
    def test_digest_matches_sha256(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "blob.bin")
            with open(path, "wb") as fh:
                fh.write(b"blitz")
            expected = hashlib.sha256(b"blitz").hexdigest()
            self.assertEqual(sync_pac.file_digest(path), expected)


class MainIntegrationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.asar = os.path.join(self.tmp, "app.asar")
        self.domains = os.path.join(self.tmp, "domains.txt")
        self.out = os.path.join(self.tmp, "build")
        with open(self.domains, "w", encoding="utf-8") as fh:
            fh.write("# fixture\nads.example.com\n")

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, *extra: str) -> int:
        argv = [
            "sync_pac.py",
            "--asar",
            self.asar,
            "--domains",
            self.domains,
            "--out",
            self.out,
        ] + list(extra)
        old = sys.argv
        sys.argv = argv
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                io.StringIO()
            ):
                return sync_pac.main()
        finally:
            sys.argv = old

    def test_regenerates_artifacts_and_state(self):
        build_asar(self.asar, "1.2.3")
        self.assertEqual(self._run(), 0)
        for name in ("blitz.pac", "blitz-min.pac", "blitz-pac-url.txt"):
            self.assertTrue(
                os.path.exists(os.path.join(self.out, name)), "missing %s" % name
            )
        with open(os.path.join(self.out, ".state.json"), encoding="utf-8") as fh:
            state = json.load(fh)
        self.assertEqual(state["version"], "1.2.3")
        self.assertEqual(state["domain_count"], 1)

    def test_up_to_date_run_keeps_existing_artifacts(self):
        build_asar(self.asar, "1.2.3")
        self.assertEqual(self._run(), 0)
        pac = os.path.join(self.out, "blitz.pac")
        with open(pac, "w", encoding="ascii") as fh:
            fh.write("SENTINEL")
        self.assertEqual(self._run(), 0)
        with open(pac, encoding="ascii") as fh:
            self.assertEqual(fh.read(), "SENTINEL")

    def _expected_url(self) -> str:
        domains = sync_pac.load_domains(self.domains)
        return sync_pac.data_url(sync_pac.compact_pac(domains))

    def test_truncated_pac_url_with_matching_state_regenerates(self):
        # Regression: an interrupted write used to leave an empty
        # blitz-pac-url.txt behind, and the version+digest short-circuit then
        # considered the build "up to date" forever, launching Blitz with an
        # empty --proxy-pac-url value.
        build_asar(self.asar, "1.2.3")
        self.assertEqual(self._run(), 0)
        url_path = os.path.join(self.out, "blitz-pac-url.txt")
        with open(url_path, "w", encoding="ascii") as fh:
            fh.write("")
        self.assertEqual(self._run(), 0)
        with open(url_path, encoding="ascii") as fh:
            self.assertEqual(fh.read(), self._expected_url())

    def test_corrupted_pac_url_content_regenerates(self):
        build_asar(self.asar, "1.2.3")
        self.assertEqual(self._run(), 0)
        url_path = os.path.join(self.out, "blitz-pac-url.txt")
        with open(url_path, "w", encoding="ascii") as fh:
            fh.write("data:application/x-ns-proxy-autoconfig,STALE")
        self.assertEqual(self._run(), 0)
        with open(url_path, encoding="ascii") as fh:
            self.assertEqual(fh.read(), self._expected_url())

    def test_empty_pac_body_regenerates(self):
        build_asar(self.asar, "1.2.3")
        self.assertEqual(self._run(), 0)
        mini = os.path.join(self.out, "blitz-min.pac")
        with open(mini, "w", encoding="ascii"):
            pass
        self.assertEqual(self._run(), 0)
        self.assertGreater(os.path.getsize(mini), 0)

    def test_regeneration_leaves_no_temp_files(self):
        build_asar(self.asar, "1.2.3")
        self.assertEqual(self._run(), 0)
        self.assertEqual(self._run("--force"), 0)
        leftovers = [n for n in os.listdir(self.out) if n.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_version_change_regenerates_and_marks_cache_clear(self):
        build_asar(self.asar, "1.2.3")
        self.assertEqual(self._run(), 0)
        build_asar(self.asar, "1.2.4")
        self.assertEqual(self._run(), 0)
        with open(os.path.join(self.out, ".state.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["version"], "1.2.4")
        marker = os.path.join(self.out, ".cache-clear")
        self.assertTrue(os.path.exists(marker))
        with open(marker, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "version 1.2.3 -> 1.2.4")

    def test_domain_digest_change_same_version_marks_cache_clear(self):
        build_asar(self.asar, "1.2.3")
        self.assertEqual(self._run(), 0)
        marker = os.path.join(self.out, ".cache-clear")
        os.remove(marker)
        with open(self.domains, "w", encoding="utf-8") as fh:
            fh.write("# fixture\nads.example.com\ntracker.example.net\n")
        self.assertEqual(self._run(), 0)
        with open(marker, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "domains changed")

    def test_force_without_change_writes_no_marker(self):
        build_asar(self.asar, "1.2.3")
        self.assertEqual(self._run(), 0)
        marker = os.path.join(self.out, ".cache-clear")
        os.remove(marker)
        self.assertEqual(self._run("--force"), 0)
        self.assertFalse(os.path.exists(marker))

    def test_first_run_without_state_marks_cache_clear(self):
        build_asar(self.asar, "1.2.3")
        self.assertEqual(self._run(), 0)
        with open(os.path.join(self.out, ".cache-clear"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "first run")

    def test_up_to_date_short_circuit_writes_no_marker(self):
        build_asar(self.asar, "1.2.3")
        self.assertEqual(self._run(), 0)
        marker = os.path.join(self.out, ".cache-clear")
        os.remove(marker)
        self.assertEqual(self._run(), 0)
        self.assertFalse(os.path.exists(marker))

    def test_missing_asar_exits_1(self):
        self.assertEqual(self._run(), 1)

    def test_bom_domain_list_regenerates(self):
        build_asar(self.asar, "1.2.3")
        with open(self.domains, "w", encoding="utf-8-sig") as fh:
            fh.write("# bom fixture\nads.example.com\n")
        self.assertEqual(self._run(), 0)
        self.assertTrue(os.path.exists(os.path.join(self.out, "blitz.pac")))

    def test_bad_domain_list_exits_1_without_traceback(self):
        build_asar(self.asar, "1.2.3")
        with open(self.domains, "w", encoding="utf-8") as fh:
            fh.write("bad host.com\n")
        err = io.StringIO()
        old = sys.argv
        sys.argv = [
            "sync_pac.py",
            "--asar",
            self.asar,
            "--domains",
            self.domains,
            "--out",
            self.out,
        ]
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                code = sync_pac.main()
        finally:
            sys.argv = old
        self.assertEqual(code, 1)
        self.assertIn("ERROR:", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())

    def test_non_dict_state_json_is_ignored(self):
        build_asar(self.asar, "1.2.3")
        os.makedirs(self.out, exist_ok=True)
        with open(os.path.join(self.out, ".state.json"), "w", encoding="utf-8") as fh:
            fh.write("[1, 2, 3]")
        self.assertEqual(self._run(), 0)
        with open(os.path.join(self.out, ".state.json"), encoding="utf-8") as fh:
            self.assertIsInstance(json.load(fh), dict)


class DefaultAsarTests(unittest.TestCase):
    def test_default_asar_path_is_resolved_at_call_time(self):
        old = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = os.path.join(os.sep, "tmp", "blitz-lazy")
        try:
            expected = os.path.join(
                os.sep, "tmp", "blitz-lazy", "Programs", "Blitz", "resources", "app.asar"
            )
            self.assertEqual(sync_pac.default_asar_path(), expected)
        finally:
            if old is None:
                os.environ.pop("LOCALAPPDATA", None)
            else:
                os.environ["LOCALAPPDATA"] = old


if __name__ == "__main__":
    unittest.main()
