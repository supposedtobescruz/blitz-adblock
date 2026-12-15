"""Hermetic tests for update_psl: bounded download + PSL sanity validation."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import update_psl  # noqa: E402


class FakeResponse:
    def __init__(self, payload: bytes):
        self.payload = payload
        self.pos = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        if size is None or size < 0:
            size = len(self.payload) - self.pos
        chunk = self.payload[self.pos:self.pos + size]
        self.pos += len(chunk)
        return chunk


def _valid_psl(rule_count=5010):
    lines = [
        "// ===BEGIN ICANN DOMAINS===",
        "com",
        "co.uk",
        "com.tr",
    ]
    lines += ["r%d.example.com" % i for i in range(rule_count)]
    lines += [
        "// ===END ICANN DOMAINS===",
        "// ===BEGIN PRIVATE DOMAINS===",
        "cloudfront.net",
        "github.io",
        "// ===END PRIVATE DOMAINS===",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


class DownloadTests(unittest.TestCase):
    def test_download_streams_in_chunks(self):
        payload = _valid_psl(10)
        with mock.patch.object(
            update_psl.urllib.request, "urlopen", return_value=FakeResponse(payload)
        ):
            self.assertEqual(update_psl.download("https://example.invalid/psl"), payload)

    def test_download_over_cap_raises(self):
        payload = b"x" * (update_psl.MAX_DOWNLOAD_BYTES + 1)
        with mock.patch.object(
            update_psl.urllib.request, "urlopen", return_value=FakeResponse(payload)
        ):
            with self.assertRaises(ValueError):
                update_psl.download("https://example.invalid/psl")


class ValidateTests(unittest.TestCase):
    def test_valid_snapshot_passes(self):
        self.assertIsNone(update_psl.validate_psl_text(_valid_psl().decode("utf-8")))

    def test_repository_snapshot_passes(self):
        path = update_psl.os.path.join(update_psl.HERE, "..", "data", "public_suffix_list.dat")
        with open(path, encoding="utf-8") as fh:
            self.assertIsNone(update_psl.validate_psl_text(fh.read()))

    def test_missing_marker_rejected(self):
        text = _valid_psl().decode("utf-8").replace("END PRIVATE DOMAINS", "END PRIVATE")
        self.assertIsNotNone(update_psl.validate_psl_text(text))

    def test_out_of_order_sections_rejected(self):
        text = (
            "// BEGIN PRIVATE DOMAINS\ncloudfront.net\ngithub.io\n"
            "// END PRIVATE DOMAINS\n// BEGIN ICANN DOMAINS\nco.uk\ncom.tr\n"
            "// END ICANN DOMAINS\n"
        )
        error = update_psl.validate_psl_text(text)
        self.assertIsNotNone(error)
        self.assertIn("order", error)

    def test_missing_representative_rule_rejected(self):
        text = _valid_psl().decode("utf-8").replace("github.io\n", "")
        error = update_psl.validate_psl_text(text)
        self.assertIsNotNone(error)
        self.assertIn("github.io", error)

    def test_bad_rule_syntax_rejected(self):
        text = _valid_psl().decode("utf-8").replace(
            "co.uk\n", "co.uk\nbad..rule*\n", 1
        )
        self.assertIsNotNone(update_psl.validate_psl_text(text))

    def test_too_few_rules_rejected(self):
        text = (
            "// BEGIN ICANN DOMAINS\nco.uk\ncom.tr\n// END ICANN DOMAINS\n"
            "// BEGIN PRIVATE DOMAINS\ncloudfront.net\ngithub.io\n// END PRIVATE DOMAINS\n"
        )
        self.assertIsNotNone(update_psl.validate_psl_text(text))


class MainTests(unittest.TestCase):
    def test_main_writes_valid_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "psl.dat")
            payload = _valid_psl()
            with mock.patch.object(
                update_psl, "download", return_value=payload
            ):
                with mock.patch.object(sys, "argv", ["update_psl.py", "-o", out]):
                    self.assertEqual(update_psl.main(), 0)
            with open(out, "rb") as fh:
                self.assertEqual(fh.read(), payload)

    def test_main_keeps_existing_file_on_invalid_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "psl.dat")
            with open(out, "wb") as fh:
                fh.write(b"original")
            with mock.patch.object(update_psl, "download", return_value=b"junk"):
                with mock.patch.object(sys, "argv", ["update_psl.py", "-o", out]):
                    self.assertEqual(update_psl.main(), 1)
            with open(out, "rb") as fh:
                self.assertEqual(fh.read(), b"original")


if __name__ == "__main__":
    unittest.main()
