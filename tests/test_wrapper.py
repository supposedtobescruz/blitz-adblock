"""Hermetic tests for the IFEO wrapper (installer/BlitzNoAdsWrapper.cs).

The wrapper and a recorder stand-in for Blitz are compiled with the in-box .NET
Framework csc.exe into a temporary directory. The recorder writes its argv and
its own exe name to FAKE_RECORD, so the hardlink refresh and the injected
arguments are observed end to end without ever touching a real Blitz install,
the registry or an IFEO key.

Skipped when csc.exe is unavailable.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WRAPPER_SOURCE = os.path.join(ROOT, "installer", "BlitzNoAdsWrapper.cs")

CSC_CANDIDATES = [
    r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
    r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe",
]
CSC = next((path for path in CSC_CANDIDATES if os.path.exists(path)), None)

PAC_URL = "data:application/x-ns-proxy-autoconfig,function%20FindProxyForURL()%7B%7D"

RECORDER_SOURCE = r"""
using System;
using System.Diagnostics;
using System.IO;
using System.Text;

internal static class FakeApp
{
    private static int Main(string[] args)
    {
        string path = Environment.GetEnvironmentVariable("FAKE_RECORD");
        if (!string.IsNullOrEmpty(path))
        {
            string exe = Process.GetCurrentProcess().MainModule.FileName;
            using (StreamWriter writer = new StreamWriter(path, false, new UTF8Encoding(false)))
            {
                writer.WriteLine(Path.GetFileName(exe));
                foreach (string arg in args)
                {
                    writer.WriteLine(arg);
                }
            }
        }

        return 0;
    }
}
"""


def _csc(arguments, framework_dir, timeout=120):
    result = subprocess.run(
        [CSC, "/nologo"] + list(arguments),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.returncode != 0:
        raise AssertionError("csc failed: %s\n%s" % (result.stdout, result.stderr))
    return result


def _cleanup_with_retry(tempdir, timeout=30.0):
    # The wrapper spawns the recorder fire-and-forget (Process.Start, no
    # wait), so the recorder can still be exiting — holding its exe image
    # locked — when a test finishes. Windows then refuses the unlink.
    # Remove the tree ourselves with real sleeps between attempts (a
    # locked exe can surface as PermissionError, NotADirectoryError and
    # friends depending on Python version), and never raise: temp litter
    # is acceptable, a cleanup ERROR on a passed test is not.
    path = tempdir.name
    deadline = time.monotonic() + timeout
    while True:
        if not os.path.exists(path):
            break
        try:
            shutil.rmtree(path, ignore_errors=False)
            break
        except OSError:
            if time.monotonic() >= deadline:
                shutil.rmtree(path, ignore_errors=True)
                break
            time.sleep(0.25)
    try:
        tempdir.cleanup()
    except Exception:
        pass


def _wait_for_record(path, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.exists(path) and os.path.getsize(path) > 0:
            with open(path, encoding="utf-8") as fh:
                lines = [line.rstrip("\r\n") for line in fh if line.strip()]
            if lines:
                return lines
        time.sleep(0.1)
    raise AssertionError("recorder did not write %s" % path)


@unittest.skipUnless(CSC, "in-box .NET Framework csc.exe is required")
class WrapperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._build = tempfile.TemporaryDirectory()
        cls.build = cls._build.name
        cls.framework = os.path.dirname(CSC)

        recorder_source = os.path.join(cls.build, "FakeApp.cs")
        with open(recorder_source, "w", encoding="ascii") as fh:
            fh.write(RECORDER_SOURCE)
        cls.recorder = os.path.join(cls.build, "recorder.exe")
        _csc(
            [
                "/target:exe",
                "/optimize+",
                "/out:" + cls.recorder,
                "/reference:" + os.path.join(cls.framework, "System.dll"),
                recorder_source,
            ],
            cls.framework,
        )

        cls.wrapper = os.path.join(cls.build, "BlitzNoAdsWrapper.exe")
        _csc(
            [
                "/target:winexe",
                "/optimize+",
                "/out:" + cls.wrapper,
                "/reference:" + os.path.join(cls.framework, "System.dll"),
                "/reference:" + os.path.join(cls.framework, "System.Windows.Forms.dll"),
                "/reference:" + os.path.join(cls.framework, "System.Web.Extensions.dll"),
                WRAPPER_SOURCE,
            ],
            cls.framework,
        )

    @classmethod
    def tearDownClass(cls):
        _cleanup_with_retry(cls._build)

    def setUp(self):
        self._install = tempfile.TemporaryDirectory()
        self.install_dir = self._install.name
        self.target = os.path.join(self.install_dir, "FakeBlitz.exe")
        self.real = os.path.join(self.install_dir, "FakeReal.exe")
        shutil.copy2(self.recorder, self.target)
        self.pac_file = os.path.join(self.install_dir, "pac-url.txt")
        with open(self.pac_file, "w", encoding="ascii") as fh:
            fh.write(PAC_URL + "\n")
        self.config = os.path.join(self.install_dir, "wrapper.config.json")
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "TargetExeName": "FakeBlitz.exe",
                    "RealExeName": "FakeReal.exe",
                    "InstallDir": self.install_dir,
                    "PacUrlFile": self.pac_file,
                    "ProxyPortFile": "",
                },
                fh,
            )
        self.log = os.path.join(self.install_dir, "build", "wrapper.log")

    def tearDown(self):
        _cleanup_with_retry(self._install)

    def _write_config(self, proxy_port_file=""):
        with open(self.config, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "TargetExeName": "FakeBlitz.exe",
                    "RealExeName": "FakeReal.exe",
                    "InstallDir": self.install_dir,
                    "PacUrlFile": self.pac_file,
                    "ProxyPortFile": proxy_port_file,
                },
                fh,
            )

    def _run(self, args, env_extra=None, timeout=60):
        record = os.path.join(self.install_dir, "record-%s.txt" % uuid.uuid4().hex)
        env = dict(os.environ)
        env["BLITZ_NOADS_WRAPPER_CONFIG"] = self.config
        env["FAKE_RECORD"] = record
        env.pop("BLITZADBLOCK_DISABLE", None)
        if env_extra:
            env.update(env_extra)
        proc = subprocess.run(
            [self.wrapper, self.target] + list(args),
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = _wait_for_record(record)
        return lines[0], lines[1:]

    def _log_text(self):
        if not os.path.exists(self.log):
            return ""
        with open(self.log, encoding="utf-8") as fh:
            return fh.read()

    def test_pac_injection_and_hardlink_refresh(self):
        exe_name, argv = self._run(["--updated"])
        self.assertEqual(exe_name, "FakeReal.exe")
        self.assertEqual(argv, ["--updated", "--proxy-pac-url=" + PAC_URL, "--disable-quic"])
        self.assertTrue(os.path.isfile(self.real))
        self.assertEqual(os.path.getsize(self.real), os.path.getsize(self.target))
        self.assertIn("refreshed hardlink", self._log_text())

    def test_existing_pac_argument_is_not_duplicated(self):
        provided = "--proxy-pac-url=data:application/x-ns-proxy-autoconfig,other"
        exe_name, argv = self._run([provided])
        self.assertEqual(exe_name, "FakeReal.exe")
        self.assertEqual(argv, [provided])

    def test_existing_proxy_server_argument_is_not_duplicated(self):
        provided = "--proxy-server=127.0.0.1:14000"
        _, argv = self._run([provided, "--disable-quic"])
        self.assertEqual(argv, [provided, "--disable-quic"])

    def test_child_type_launch_is_forwarded_unchanged(self):
        _, argv = self._run(["--type=renderer", "--updated"])
        self.assertEqual(argv, ["--type=renderer", "--updated"])

    def test_kill_switch_skips_injection(self):
        _, argv = self._run(["--updated"], env_extra={"BLITZADBLOCK_DISABLE": "1"})
        self.assertEqual(argv, ["--updated"])

    def test_invalid_pac_file_launches_without_injection(self):
        with open(self.pac_file, "w", encoding="ascii") as fh:
            fh.write("https://example.com/proxy.pac\n")
        _, argv = self._run(["--updated"])
        self.assertEqual(argv, ["--updated"])
        self.assertIn("PAC URL invalid", self._log_text())

    def _identity_listener(self):
        """Loopback listener answering the proxy identity probe (echo nonce)."""
        import socket
        import threading

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        listener.settimeout(0.2)
        stop = threading.Event()

        def serve():
            while not stop.is_set():
                try:
                    conn, _addr = listener.accept()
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
                    import re as _re
                    match = _re.search(br"X-BlitzNoAds-Nonce:\s*([^\r\n]+)", data, _re.I)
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

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        return listener, stop, thread

    def test_proxy_mode_injects_recorded_loopback_port(self):
        listener, stop, thread = self._identity_listener()
        port = listener.getsockname()[1]
        try:
            port_file = os.path.join(self.install_dir, "proxy-port.txt")
            with open(port_file, "w", encoding="ascii") as fh:
                fh.write("%d\n" % port)
            identity_file = os.path.join(self.install_dir, "proxy-identity.txt")
            with open(identity_file, "w", encoding="ascii") as fh:
                fh.write("%d testnonce42\n" % port)
            self._write_config(proxy_port_file=port_file)
            _, argv = self._run(["--updated"])
        finally:
            stop.set()
            listener.close()
            thread.join(timeout=3)
        self.assertEqual(
            argv,
            ["--updated", "--proxy-server=127.0.0.1:%d" % port, "--disable-quic"],
        )

    def test_plain_listener_without_identity_falls_back_to_pac(self):
        import socket
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        port = listener.getsockname()[1]
        try:
            port_file = os.path.join(self.install_dir, "proxy-port.txt")
            with open(port_file, "w", encoding="ascii") as fh:
                fh.write("%d\n" % port)
            identity_file = os.path.join(self.install_dir, "proxy-identity.txt")
            with open(identity_file, "w", encoding="ascii") as fh:
                fh.write("%d testnonce42\n" % port)
            self._write_config(proxy_port_file=port_file)
            _, argv = self._run(["--updated"])
        finally:
            listener.close()
        self.assertEqual(
            argv,
            ["--updated", "--proxy-pac-url=" + PAC_URL, "--disable-quic"],
        )

    def test_proxy_identity_port_mismatch_falls_back_to_pac(self):
        listener, stop, thread = self._identity_listener()
        port = listener.getsockname()[1]
        wrong_port = port + 1 if port < 65535 else port - 1
        try:
            port_file = os.path.join(self.install_dir, "proxy-port.txt")
            with open(port_file, "w", encoding="ascii") as fh:
                fh.write("%d\n" % port)
            identity_file = os.path.join(self.install_dir, "proxy-identity.txt")
            with open(identity_file, "w", encoding="ascii") as fh:
                fh.write("%d testnonce42\n" % wrong_port)
            self._write_config(proxy_port_file=port_file)
            _, argv = self._run(["--updated"])
        finally:
            stop.set()
            listener.close()
            thread.join(timeout=3)
        self.assertEqual(
            argv,
            ["--updated", "--proxy-pac-url=" + PAC_URL, "--disable-quic"],
        )

    def test_missing_proxy_port_file_falls_back_to_pac(self):
        self._write_config(
            proxy_port_file=os.path.join(self.install_dir, "proxy-port.txt")
        )
        _, argv = self._run(["--updated"])
        self.assertEqual(argv, ["--updated", "--proxy-pac-url=" + PAC_URL, "--disable-quic"])

    def test_existing_same_version_hardlink_is_not_recreated(self):
        self._run(["--updated"])
        before = os.stat(self.real).st_mtime_ns
        log_before = self._log_text().count("refreshed hardlink")
        self._run(["--updated"])
        self.assertEqual(os.stat(self.real).st_mtime_ns, before)
        self.assertEqual(self._log_text().count("refreshed hardlink"), log_before)

    def test_same_size_update_via_rename_refreshes_hardlink(self):
        def _sha256(path):
            with open(path, "rb") as fh:
                return hashlib.sha256(fh.read()).hexdigest()

        # Baseline: first launch creates the hardlink to build A.
        self._run(["--updated"])
        self.assertEqual(_sha256(self.real), _sha256(self.target))

        # Build B from identical source: same size, no version resource,
        # different MVID/content hash — the same-length update case that
        # length/version checks alone cannot see.
        recorder_b = os.path.join(self.build, "recorder-b.exe")
        recorder_source = os.path.join(self.build, "FakeApp.cs")
        _csc(
            [
                "/target:exe",
                "/optimize+",
                "/out:" + recorder_b,
                "/reference:" + os.path.join(self.framework, "System.dll"),
                recorder_source,
            ],
            self.framework,
        )
        if os.path.getsize(recorder_b) != os.path.getsize(self.target):
            self.skipTest("recorder builds differ in size; rename case not pinned")
        if _sha256(recorder_b) == _sha256(self.target):
            self.skipTest("recorder builds are byte-identical; cannot distinguish")

        # Updater-style rename-replace (new inode), then relaunch.
        os.replace(recorder_b, self.target)
        log_before = self._log_text().count("refreshed hardlink")
        self._run(["--updated"])
        self.assertEqual(_sha256(self.real), _sha256(self.target))
        self.assertEqual(
            self._log_text().count("refreshed hardlink"), log_before + 1
        )

    def test_update_cycle_replace_and_relaunch(self):
        # Issue #12 scenario, CI-runnable form: Blitz v1 installed and
        # launched through the wrapper; a self-update rename-replaces
        # Blitz.exe with v2 (new version resource); the next launch must
        # refresh the BlitzReal hardlink to v2 and spawn v2 with the
        # original arguments preserved. This cannot observe a REAL Blitz
        # updater (none exists on CI runners) — it pins the wrapper
        # contract the real update relies on.
        def _sha256(path):
            with open(path, "rb") as fh:
                return hashlib.sha256(fh.read()).hexdigest()

        def _build_variant(name, file_version):
            source = os.path.join(self.build, name + ".cs")
            # Assembly attributes must follow ALL using directives (CS1529
            # on the in-box csc), so splice them between the recorder's
            # using block and its type declaration.
            body = RECORDER_SOURCE.split("internal static class", 1)[1]
            variant = (
                "using System;\n"
                "using System.Diagnostics;\n"
                "using System.IO;\n"
                "using System.Reflection;\n"
                "using System.Text;\n"
                + ('[assembly: AssemblyFileVersion("%s")]\n' % file_version)
                + ('[assembly: AssemblyVersion("%s")]\n' % file_version)
                + "\ninternal static class"
                + body
            )
            with open(source, "w", encoding="ascii") as fh:
                fh.write(variant)
            exe = os.path.join(self.build, name + ".exe")
            _csc(
                [
                    "/target:exe",
                    "/optimize+",
                    "/out:" + exe,
                    "/reference:" + os.path.join(self.framework, "System.dll"),
                    source,
                ],
                self.framework,
            )
            return exe

        v1 = _build_variant("FakeBlitzV1", "1.0.0.0")
        v2 = _build_variant("FakeBlitzV2", "2.0.0.0")
        if _sha256(v1) == _sha256(v2):
            self.skipTest("variant builds are byte-identical; cannot distinguish")

        hash_v1 = _sha256(v1)
        hash_v2 = _sha256(v2)
        shutil.copy2(v1, self.target)
        exe_name, argv = self._run(["--autostart"])
        self.assertEqual(exe_name, "FakeReal.exe")
        self.assertEqual(_sha256(self.real), hash_v1)

        # Updater-style rename-replace, then the relaunch IFEO would deliver.
        os.replace(v2, self.target)
        exe_name, argv = self._run(["--autostart"])
        self.assertEqual(exe_name, "FakeReal.exe")
        self.assertIn("--autostart", argv)
        self.assertEqual(_sha256(self.real), hash_v2)
        self.assertGreaterEqual(self._log_text().count("refreshed hardlink"), 2)

    def test_relocated_blitz_uses_argv0_sibling_real_exe(self):
        relocated_root = tempfile.TemporaryDirectory()
        self.addCleanup(relocated_root.cleanup)
        relocated_dir = os.path.join(relocated_root.name, "relocated")
        os.makedirs(relocated_dir)
        relocated_target = os.path.join(relocated_dir, "FakeBlitz.exe")
        shutil.copy2(self.recorder, relocated_target)
        # The configured install dir no longer holds the app.
        os.remove(self.target)

        record = os.path.join(self.install_dir, "record-relocated.txt")
        env = dict(os.environ)
        env["BLITZ_NOADS_WRAPPER_CONFIG"] = self.config
        env["FAKE_RECORD"] = record
        env.pop("BLITZADBLOCK_DISABLE", None)
        proc = subprocess.run(
            [self.wrapper, relocated_target, "--updated"],
            capture_output=True, text=True, timeout=60, env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        lines = _wait_for_record(record)
        self.assertEqual(lines[0], "FakeReal.exe")
        self.assertEqual(
            lines[1:],
            ["--updated", "--proxy-pac-url=" + PAC_URL, "--disable-quic"],
        )
        self.assertTrue(os.path.isfile(os.path.join(relocated_dir, "FakeReal.exe")))
        self.assertFalse(os.path.exists(self.real))

    def test_wer_hardlink_refreshed_and_no_temp_left(self):
        source = os.path.join(self.install_dir, "FakeBlitz_wer.dll")
        with open(source, "wb") as fh:
            fh.write(b"new-wer-bytes")
        destination = os.path.join(self.install_dir, "fakereal_wer.dll")
        with open(destination, "wb") as fh:
            fh.write(b"old")
        self._run(["--updated"])
        with open(destination, "rb") as fh:
            self.assertEqual(fh.read(), b"new-wer-bytes")
        import glob as _glob
        self.assertEqual(_glob.glob(destination + ".tmp-*"), [])

    def test_deleted_hardlink_is_recreated(self):
        self._run(["--updated"])
        os.remove(self.real)
        self.assertFalse(os.path.exists(self.real))
        exe_name, _ = self._run(["--updated"])
        self.assertEqual(exe_name, "FakeReal.exe")
        self.assertTrue(os.path.isfile(self.real))
        self.assertEqual(os.path.getsize(self.real), os.path.getsize(self.target))

    def test_stale_hardlink_is_refreshed(self):
        self._run(["--updated"])
        # A different file standing in for an outdated Blitz.exe is replaced by
        # a hardlink to the current target.
        os.remove(self.real)
        with open(self.real, "wb") as fh:
            fh.write(b"not the real exe")
        self._run(["--updated"])
        self.assertEqual(os.path.getsize(self.real), os.path.getsize(self.target))


if __name__ == "__main__":
    unittest.main()
