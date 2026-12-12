"""Hermetic tests for asar_inject.py live-install gate.

Every path lives in a temp dir (fake app.asar/backup via --asar/--backup);
the real Blitz install is never touched.
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "asar_inject.py")
ENV_VAR = "BLITZ_NOADS_ALLOW_ASAR_APPLY"


def build_asar(path: str, index_js: bytes) -> None:
    package = json.dumps({"name": "blitz-test", "version": "1.0.0"}).encode("utf-8")
    header = {
        "files": {
            "package.json": {"offset": "0", "size": str(len(package))},
            "src": {
                "files": {
                    "index.js": {
                        "offset": str(len(package)),
                        "size": str(len(index_js)),
                    }
                }
            },
        }
    }
    raw = json.dumps(header).encode("utf-8")
    padded = raw + b"\0" * ((-len(raw)) % 4)
    total = 8 + len(padded)
    with open(path, "wb") as fh:
        fh.write(struct.pack("<IIII", 4, total, total - 8, len(raw)))
        fh.write(padded)
        fh.write(package)
        fh.write(index_js)


class AsarInjectGateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.backup = os.path.join(self.tmp, "app.asar.backup")
        self.asar = os.path.join(self.tmp, "app.asar")
        build_asar(self.backup, b"original-index();\n")
        with open(self.backup, "rb") as fh:
            pristine = fh.read()
        with open(self.asar, "wb") as fh:
            fh.write(pristine)
        self.pristine = pristine
        self.payload = os.path.join(self.tmp, "payload.js")
        with open(self.payload, "w", encoding="utf-8") as fh:
            fh.write("/*PAYLOAD-MARKER*/\n")

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, *args, allow=False):
        env = dict(os.environ)
        env.pop(ENV_VAR, None)
        if allow:
            env[ENV_VAR] = "1"
        return subprocess.run(
            [
                sys.executable, SCRIPT,
                "--asar", self.asar,
                "--backup", self.backup,
            ] + list(args),
            capture_output=True, text=True, timeout=60, env=env,
        )

    def _asar_bytes(self) -> bytes:
        with open(self.asar, "rb") as fh:
            return fh.read()

    def test_apply_refused_without_env_no_writes(self):
        result = self._run("--inject", self.payload, "--apply")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(ENV_VAR, result.stderr)
        self.assertEqual(self._asar_bytes(), self.pristine)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "app.patched.asar")))

    def test_restore_refused_without_env_no_writes(self):
        with open(self.asar, "wb") as fh:
            fh.write(b"sentinel-modified")
        result = self._run("--restore")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(ENV_VAR, result.stderr)
        self.assertEqual(self._asar_bytes(), b"sentinel-modified")

    def test_apply_with_env_patches_temp_asar(self):
        result = self._run("--inject", self.payload, "--apply", allow=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = self._asar_bytes()
        self.assertIn(b"PAYLOAD-MARKER", data)
        self.assertIn(b"original-index();", data)
        self.assertNotEqual(data, self.pristine)

    def test_restore_with_env_restores_temp_asar(self):
        with open(self.asar, "wb") as fh:
            fh.write(b"sentinel-modified")
        result = self._run("--restore", allow=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self._asar_bytes(), self.pristine)


if __name__ == "__main__":
    unittest.main()
