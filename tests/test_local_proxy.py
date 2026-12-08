"""Hermetic tests for the loopback filtering proxy prototype.

Everything runs on 127.0.0.1 with ephemeral ports. Blocked-host tests never
resolve or connect to the blocked name: the proxy must answer 403 before any
DNS or TCP work. No Blitz process is launched.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(ROOT, "scripts")
DOMAINS = os.path.join(ROOT, "domains.txt")
sys.path.insert(0, SCRIPTS)

import local_proxy  # noqa: E402


def _connect(port: int, timeout: float = 5.0) -> socket.socket:
    return socket.create_connection(("127.0.0.1", port), timeout=timeout)


def _recv_all(sock: socket.socket, timeout: float = 5.0) -> bytes:
    sock.settimeout(timeout)
    chunks = []
    while True:
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            break
        except OSError:
            break
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _recv_until(sock: socket.socket, marker: bytes, limit: int = 65536):
    sock.settimeout(5.0)
    data = b""
    while marker not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
        if len(data) > limit:
            break
    head, _, rest = data.partition(marker)
    return head + marker, rest


def _wait_for_log(path: str, needle: str, timeout: float = 5.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            text = ""
        if needle in text:
            return text
        time.sleep(0.05)
    raise AssertionError("log line not found: %r" % needle)


class OriginServer:
    """Threaded loopback origin: HTTP 200 mode or raw-banner tunnel mode."""

    def __init__(self, mode: str = "http", body: bytes = b"origin-body"):
        self.mode = mode
        self.body = body
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.accepted = 0
        self.shutdown = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while not self.shutdown.is_set():
            try:
                conn, _addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.accepted += 1
            try:
                self._handle(conn)
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _handle(self, conn: socket.socket) -> None:
        conn.settimeout(5.0)
        if self.mode == "tunnel":
            conn.sendall(b"TUNNEL-BANNER\n")
            try:
                data = conn.recv(4096)
            except socket.timeout:
                return
            if data:
                conn.sendall(b"ECHO:" + data)
            return
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(4096)
            if not chunk:
                break
            data += chunk
            if len(data) > 65536:
                break
        response = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/plain\r\n"
            b"Content-Length: " + str(len(self.body)).encode("ascii") + b"\r\n"
            b"Connection: close\r\n\r\n" + self.body
        )
        conn.sendall(response)

    def close(self) -> None:
        self.shutdown.set()
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(timeout=3)


class ProxyProcess:
    def __init__(self, tempdir: str, extra_args=None, domains: str = DOMAINS):
        self.tempdir = tempdir
        self.log = os.path.join(tempdir, "local-proxy.log")
        self.out = os.path.join(tempdir, "local-proxy.out")
        self.cmd = [
            sys.executable,
            os.path.join(SCRIPTS, "local_proxy.py"),
            "--port", "0",
            "--domains", domains,
            "--log", self.log,
            "--timeout", "5",
        ]
        if extra_args:
            self.cmd.extend(extra_args)
        else:
            self.cmd.append("--no-watch")
        stdout = open(self.out, "wb")
        try:
            self.proc = subprocess.Popen(
                self.cmd,
                stdout=stdout,
                stderr=subprocess.STDOUT,
                cwd=ROOT,
            )
        finally:
            stdout.close()
        self.port = self._wait_for_port()

    def _wait_for_port(self) -> int:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            code = self.proc.poll()
            if code is not None:
                try:
                    with open(self.out, encoding="utf-8", errors="replace") as fh:
                        tail = fh.read()
                except OSError:
                    tail = ""
                raise AssertionError("proxy exited (%s): %s" % (code, tail))
            try:
                with open(self.out, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError:
                text = ""
            match = re.search(r"^PORT (\d+)$", text, re.MULTILINE)
            if match:
                return int(match.group(1))
            time.sleep(0.05)
        raise AssertionError("proxy did not print PORT within 10s")

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)


class FilterPredicateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.domains = os.path.join(self.tmp.name, "domains.txt")
        with open(self.domains, "w", encoding="utf-8") as fh:
            fh.write(
                "blitz.gg\n"
                "doubleclick.net\n"
                "ads.doubleclick.net\n"
                "example.com\n"
            )
        self.filter = local_proxy.DomainFilter.from_file(self.domains)

    def test_allowlist_wins_over_listed_domain(self):
        self.assertFalse(self.filter.is_blocked("blitz.gg"))
        self.assertFalse(self.filter.is_blocked("cdn.blitz.gg"))
        self.assertFalse(self.filter.is_blocked("blitzapp.gg"))
        self.assertFalse(self.filter.is_blocked("iesdev.com"))
        self.assertFalse(self.filter.is_blocked("championselect.net"))
        self.assertFalse(self.filter.is_blocked("cdn.championselect.net"))

    def test_suffix_and_registrable_cases(self):
        self.assertTrue(self.filter.is_blocked("doubleclick.net"))
        self.assertTrue(self.filter.is_blocked("ads.doubleclick.net"))
        self.assertTrue(self.filter.is_blocked("x.doubleclick.net"))
        self.assertTrue(self.filter.is_blocked("a.example.com"))
        self.assertFalse(self.filter.is_blocked("notexample.com"))
        self.assertFalse(self.filter.is_blocked("example.com.evil.test"))

    def test_normalisation(self):
        self.assertTrue(self.filter.is_blocked("  DOUBLECLICK.NET.  "))
        self.assertTrue(self.filter.is_blocked("ads.doubleclick.net:443"))
        self.assertFalse(self.filter.is_blocked(""))

    def test_should_exit_never_seen_does_not_exit(self):
        self.assertFalse(local_proxy.should_exit(False, False, 0))
        self.assertFalse(local_proxy.should_exit(False, False, 99))

    def test_should_exit_seen_and_alive_stays(self):
        self.assertFalse(local_proxy.should_exit(True, True, 99))

    def test_should_exit_seen_then_gone_twice(self):
        self.assertFalse(local_proxy.should_exit(True, False, 1))
        self.assertTrue(local_proxy.should_exit(True, False, 2))
        self.assertTrue(local_proxy.should_exit(True, False, 3))

    def test_watch_state_exits_after_startup_grace_if_never_seen(self):
        watch = local_proxy.WatchState(lambda: False, interval=0.01, startup_grace=5.0)
        watch.started = 0.0
        watch.last_poll = 0.0
        self.assertFalse(watch.tick(4.0))
        self.assertTrue(watch.tick(6.0))
        self.assertIn("never appeared", watch.reason)


class ProxyIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.origin = None
        self.proxy = None

    def tearDown(self):
        if self.proxy is not None:
            self.proxy.stop()
        if self.origin is not None:
            self.origin.close()

    def _start_proxy(self, extra_args=None):
        self.proxy = ProxyProcess(self.tmp.name, extra_args)
        return self.proxy

    def _start_origin(self, mode="http"):
        self.origin = OriginServer(mode=mode)
        return self.origin

    def test_blocked_connect_is_fast_403_and_logged(self):
        proxy = self._start_proxy()
        started = time.monotonic()
        sock = _connect(proxy.port)
        try:
            sock.sendall(
                b"CONNECT doubleclick.net:443 HTTP/1.1\r\n"
                b"Host: doubleclick.net:443\r\n\r\n"
            )
            response = _recv_all(sock)
        finally:
            sock.close()
        elapsed = time.monotonic() - started
        self.assertIn(b"403", response)
        self.assertLess(elapsed, 5.0)
        text = _wait_for_log(
            proxy.log, "BLOCK CONNECT doubleclick.net:443")
        self.assertIn("BLOCK CONNECT doubleclick.net:443", text)

    def test_blocked_loopback_target_never_reaches_origin(self):
        origin = self._start_origin(mode="http")
        domains = os.path.join(self.tmp.name, "blocked-domains.txt")
        with open(domains, "w", encoding="utf-8") as fh:
            fh.write("127.0.0.1\n")
        self.proxy = ProxyProcess(self.tmp.name, domains=domains)
        sock = _connect(self.proxy.port)
        try:
            sock.sendall(
                ("CONNECT 127.0.0.1:%d HTTP/1.1\r\n"
                 "Host: 127.0.0.1:%d\r\n\r\n" % (origin.port, origin.port)
                 ).encode("ascii")
            )
            response = _recv_all(sock)
        finally:
            sock.close()
        self.assertIn(b"403", response)
        time.sleep(0.1)
        self.assertEqual(origin.accepted, 0)

    def test_allowed_connect_tunnel_relays_banner(self):
        origin = self._start_origin(mode="tunnel")
        proxy = self._start_proxy()
        sock = _connect(proxy.port)
        try:
            sock.sendall(
                ("CONNECT 127.0.0.1:%d HTTP/1.1\r\n"
                 "Host: 127.0.0.1:%d\r\n\r\n" % (origin.port, origin.port)
                 ).encode("ascii")
            )
            head, rest = _recv_until(sock, b"\r\n\r\n")
            self.assertIn(b"200 Connection Established", head)
            sock.sendall(b"ping\n")
            data = rest + _recv_all(sock)
        finally:
            sock.close()
        self.assertIn(b"TUNNEL-BANNER", data)
        self.assertIn(b"ECHO:ping", data)
        _wait_for_log(proxy.log, "ALLOW CONNECT 127.0.0.1:%d" % origin.port)

    def test_allowed_http_absolute_form(self):
        origin = self._start_origin(mode="http")
        proxy = self._start_proxy()
        sock = _connect(proxy.port)
        try:
            sock.sendall(
                ("GET http://127.0.0.1:%d/x HTTP/1.1\r\n"
                 "Host: 127.0.0.1:%d\r\n"
                 "Connection: close\r\n\r\n" % (origin.port, origin.port)
                 ).encode("ascii")
            )
            response = _recv_all(sock)
        finally:
            sock.close()
        self.assertIn(b"200 OK", response)
        self.assertIn(b"origin-body", response)
        _wait_for_log(proxy.log, "ALLOW HTTP 127.0.0.1")

    def test_blocked_http_absolute_form(self):
        proxy = self._start_proxy()
        sock = _connect(proxy.port)
        try:
            sock.sendall(
                b"GET http://doubleclick.net/x HTTP/1.1\r\n"
                b"Host: doubleclick.net\r\n"
                b"Connection: close\r\n\r\n"
            )
            response = _recv_all(sock)
        finally:
            sock.close()
        self.assertIn(b"403", response)
        _wait_for_log(proxy.log, "BLOCK HTTP doubleclick.net")

    def test_origin_form_uses_host_header_and_blocks(self):
        proxy = self._start_proxy()
        sock = _connect(proxy.port)
        try:
            sock.sendall(
                b"GET /x HTTP/1.1\r\n"
                b"Host: doubleclick.net\r\n"
                b"Connection: close\r\n\r\n"
            )
            response = _recv_all(sock)
        finally:
            sock.close()
        self.assertIn(b"403", response)
        _wait_for_log(proxy.log, "BLOCK HTTP doubleclick.net")


class WatchLifecycleTests(unittest.TestCase):
    def test_proxy_exits_after_watched_pid_dies(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"]
        )
        self.addCleanup(lambda: child.poll() is None and child.kill())
        proxy = ProxyProcess(
            tmp.name,
            [
                "--watch-pid", str(child.pid),
                "--watch-interval", "0.2",
                "--startup-grace", "10",
                "--max-seconds", "60",
            ],
        )
        try:
            child.kill()
            child.wait(timeout=10)
            deadline = time.monotonic() + 20.0
            while time.monotonic() < deadline:
                if proxy.proc.poll() is not None:
                    break
                time.sleep(0.1)
            self.assertIsNotNone(
                proxy.proc.poll(),
                "proxy did not exit within 20s after watched pid died",
            )
        finally:
            proxy.stop()


if __name__ == "__main__":
    unittest.main()
