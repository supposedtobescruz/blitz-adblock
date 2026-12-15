"""Hermetic tests for the loopback filtering proxy prototype.

Everything runs on 127.0.0.1 with ephemeral ports. Blocked-host tests never
resolve or connect to the blocked name: the proxy must answer 403 before any
DNS or TCP work. No Blitz process is launched.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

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
        self.last_request = b""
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
        if self.mode == "halfclose":
            data = b""
            while True:
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    return
                if not chunk:
                    break
                data += chunk
            conn.sendall(b"REPLIED:" + data)
            return
        if self.mode == "chunked-echo":
            data = b""
            while True:
                # Terminal chunk only counts in the body, after the header
                # terminator: searching the whole stream for b"0\r\n\r\n"
                # false-matches a Host header whose port ends in 0
                # (e.g. "127.0.0.1:36220\r\n\r\n"), closing the exchange
                # before the body arrives.
                _head, sep, body = data.partition(b"\r\n\r\n")
                if sep and b"\r\n0\r\n\r\n" in b"\r\n" + body:
                    break
                try:
                    chunk = conn.recv(4096)
                except socket.timeout:
                    break
                if not chunk:
                    break
                data += chunk
                if len(data) > 65536:
                    break
            self.last_request = data
            conn.sendall(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Length: 0\r\n"
                b"Connection: close\r\n\r\n"
            )
            return
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(4096)
            if not chunk:
                break
            data += chunk
            if len(data) > 65536:
                break
        self.last_request = data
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


class InProcessProxy:
    """Run ProxyServer in-process so tests can inject a resolver seam."""

    def __init__(self, tempdir: str, domains_text: str, resolver=None,
                 allow_private: bool = False, timeout: float = 2.0):
        workdir = tempfile.mkdtemp(dir=tempdir)
        self.log = os.path.join(workdir, "inproc.log")
        domains_path = os.path.join(workdir, "domains.txt")
        with open(domains_path, "w", encoding="utf-8") as fh:
            fh.write(domains_text)
        self.logger = local_proxy.Logger(self.log)
        domain_filter = local_proxy.DomainFilter.from_file(domains_path)
        self.server = local_proxy.ProxyServer(
            domain_filter, self.logger, port=0, timeout=timeout,
            resolver=resolver, allow_private_targets=allow_private,
        )
        self.port = self.server.port
        self.shutdown = threading.Event()
        self.thread = threading.Thread(
            target=self.server.serve, args=(self.shutdown, 0.0), daemon=True
        )
        self.thread.start()

    def stop(self) -> None:
        self.shutdown.set()
        self.server.close()
        self.thread.join(timeout=3)
        self.logger.close()


def resolver_to(*ips):
    """Fake resolver: map any name to the given IPs as (family, ip) pairs."""
    def resolve(host, port, timeout):
        return [(socket.AF_INET, ip) for ip in ips]
    return resolve


def resolver_failing(message="fake dns failure"):
    def resolve(host, port, timeout):
        raise local_proxy.TargetResolutionError(message)
    return resolve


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
        proxy = self._start_proxy(["--allow-private-targets", "--no-watch"])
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
        proxy = self._start_proxy(["--allow-private-targets", "--no-watch"])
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


class LoaderToleranceTests(unittest.TestCase):
    def test_from_file_accepts_ip_literal_public_suffix_and_junk(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "domains.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(
                    "# comment\n"
                    "\n"
                    "  127.0.0.1  \n"
                    "com\n"
                    "  EXAMPLE.COM.  \n"
                    "doubleclick.net\n"
                )
            domain_filter = local_proxy.DomainFilter.from_file(path)
        self.assertTrue(domain_filter.is_blocked("127.0.0.1"))
        self.assertIn("com", domain_filter.domains)
        self.assertTrue(domain_filter.is_blocked("example.com"))
        self.assertTrue(domain_filter.is_blocked("ads.doubleclick.net"))


class SSRFDecisionTests(unittest.TestCase):
    def test_loopback_private_link_local_multicast_reserved_unspecified(self):
        for ip in ("127.0.0.1", "127.1.2.3", "10.0.0.1", "172.16.5.4",
                   "192.168.1.10", "169.254.1.1", "224.0.0.1", "240.0.0.1",
                   "0.0.0.0", "::1", "fe80::1", "fd00::1", "ff02::1", "::"):
            self.assertIsNotNone(local_proxy.first_blocked_ip([ip]), ip)

    def test_ipv4_mapped_ipv6_loopback_blocked(self):
        self.assertIsNotNone(local_proxy.first_blocked_ip(["::ffff:127.0.0.1"]))

    def test_public_addresses_allowed(self):
        self.assertIsNone(local_proxy.first_blocked_ip(["93.184.216.34"]))
        self.assertIsNone(local_proxy.first_blocked_ip(["8.8.8.8"]))
        self.assertIsNone(
            local_proxy.first_blocked_ip(["2001:4860:4860::8888"])
        )

    def test_mixed_list_blocks_on_any_bad_address(self):
        self.assertEqual(
            local_proxy.first_blocked_ip(["93.184.216.34", "127.0.0.1"]),
            "127.0.0.1",
        )

    def test_unparseable_fails_closed(self):
        self.assertEqual(local_proxy.first_blocked_ip(["not-an-ip"]), "not-an-ip")

    def test_ip_literal_skips_resolver(self):
        def exploding(host, port, timeout):
            raise AssertionError("resolver must not run for IP literals")

        self.assertEqual(
            local_proxy.resolve_target_ips("127.0.0.1", 80, 1.0, exploding),
            ["127.0.0.1"],
        )

    def test_rebound_name_to_loopback_is_blocked(self):
        with self.assertRaises(local_proxy.BlockedTargetError) as caught:
            local_proxy.validated_target_ips(
                "rebind.example", 443, 1.0, resolver_to("127.0.0.1")
            )
        self.assertEqual(caught.exception.ip, "127.0.0.1")

    def test_allowlisted_name_still_goes_through_ip_check(self):
        # The filter's allowlist only affects the name decision; this function
        # is the second gate and must block a rebound allowlisted name.
        domain_filter = local_proxy.DomainFilter(["doubleclick.net"])
        self.assertFalse(domain_filter.is_blocked("blitz.gg"))
        with self.assertRaises(local_proxy.BlockedTargetError):
            local_proxy.validated_target_ips(
                "blitz.gg", 443, 1.0, resolver_to("127.0.0.1")
            )

    def test_public_resolution_passes_validation(self):
        self.assertEqual(
            local_proxy.validated_target_ips(
                "example.org", 443, 1.0, resolver_to("93.184.216.34")
            ),
            ["93.184.216.34"],
        )

    def test_empty_resolution_is_a_dns_error(self):
        with self.assertRaises(local_proxy.TargetResolutionError):
            local_proxy.validated_target_ips(
                "empty.example", 443, 1.0, resolver_to()
            )

    def test_allow_private_flag_skips_ip_check_for_tests(self):
        self.assertEqual(
            local_proxy.validated_target_ips(
                "127.0.0.1", 80, 1.0, allow_private=True
            ),
            ["127.0.0.1"],
        )


class RequestFramingTests(unittest.TestCase):
    def test_content_length_absent_is_zero(self):
        self.assertEqual(local_proxy.content_length([]), 0)

    def test_content_length_valid(self):
        self.assertEqual(
            local_proxy.content_length([("Content-Length", "42")]), 42
        )

    def test_duplicate_content_length_rejected(self):
        with self.assertRaises(ValueError):
            local_proxy.content_length(
                [("Content-Length", "1"), ("content-length", "2")]
            )

    def test_non_numeric_content_length_rejected(self):
        with self.assertRaises(ValueError):
            local_proxy.content_length([("Content-Length", "abc")])

    def test_negative_content_length_rejected(self):
        with self.assertRaises(ValueError):
            local_proxy.content_length([("Content-Length", "-5")])

    def test_transfer_encoding_detection(self):
        self.assertTrue(
            local_proxy.body_is_chunked([("Transfer-Encoding", "gzip, chunked")])
        )
        self.assertFalse(
            local_proxy.body_is_chunked([("Transfer-Encoding", "gzip")])
        )


class ChunkedTrackerTests(unittest.TestCase):
    def test_split_chunks_and_trailers(self):
        tracker = local_proxy.ChunkedTracker()
        for piece in (b"4\r\nWi", b"ki\r\n5\r\npedia\r\n0\r\n",
                      b"X-Trailer: yes\r\n\r\n"):
            done = tracker.feed(piece)
        self.assertTrue(done)

    def test_incomplete_returns_false(self):
        tracker = local_proxy.ChunkedTracker()
        self.assertFalse(tracker.feed(b"4\r\nWiki\r\n"))
        self.assertFalse(tracker.feed(b"5\r\npedia\r\n"))

    def test_invalid_chunk_size_raises(self):
        tracker = local_proxy.ChunkedTracker()
        with self.assertRaises(ValueError):
            tracker.feed(b"zz\r\n")

    def test_end_offset_reports_consumed_prefix_with_overshoot(self):
        tracker = local_proxy.ChunkedTracker()
        body = b"4\r\nWiki\r\n0\r\nX-Trailer: y\r\n\r\n"
        self.assertTrue(tracker.feed(body + b"OVERSHOOT"))
        self.assertEqual(tracker.end_offset, len(body))
        self.assertEqual(body[: tracker.end_offset], body)

    def test_end_offset_across_split_feeds(self):
        tracker = local_proxy.ChunkedTracker()
        self.assertFalse(tracker.feed(b"4\r\nWi"))
        self.assertTrue(tracker.feed(b"ki\r\n0\r\n\r\nTAIL"))
        self.assertEqual(tracker.total_fed, len(b"4\r\nWiki\r\n0\r\n\r\nTAIL"))
        self.assertEqual(tracker.end_offset, len(b"4\r\nWiki\r\n0\r\n\r\n"))


class QueueSocket:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.timeouts = []

    def settimeout(self, value):
        self.timeouts.append(value)

    def recv(self, size):
        return self.chunks.pop(0) if self.chunks else b""


class ScriptedClock:
    def __init__(self, values):
        self.values = list(values)
        self.last = values[-1] if values else 0.0

    def __call__(self):
        if self.values:
            self.last = self.values.pop(0)
        return self.last


class HeaderDeadlineTests(unittest.TestCase):
    def test_no_deadline_reads_full_header(self):
        sock = QueueSocket([b"GET / HTTP/1.1\r\n", b"Host: x\r\n\r\nBODY"])
        head, rest = local_proxy.read_header(sock)
        self.assertIn(b"Host: x", head)
        self.assertEqual(rest, b"BODY")

    def test_drip_past_deadline_raises(self):
        sock = QueueSocket([b"G", b"E", b"T", b" ", b"/"])
        clock = ScriptedClock([0.0, 0.5, 1.0, 1.5, 2.0])
        with self.assertRaises(TimeoutError):
            local_proxy.read_header(sock, deadline=2.0, clock=clock)

    def test_header_within_deadline_succeeds(self):
        sock = QueueSocket([b"GET / HTTP/1.1\r\nHost: x\r\n\r\n"])
        clock = ScriptedClock([0.0])
        head, rest = local_proxy.read_header(
            sock, deadline=10.0, clock=clock
        )
        self.assertTrue(head.startswith(b"GET /"))
        self.assertEqual(rest, b"")


class LoggerRotationTests(unittest.TestCase):
    def test_rotation_happens_before_append(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "proxy.log")
            logger = local_proxy.Logger(path, max_bytes=200)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    for index in range(40):
                        logger.log("line-%02d-%s" % (index, "x" * 40))
            finally:
                logger.close()
            self.assertTrue(os.path.exists(path + ".1"))
            self.assertLessEqual(os.path.getsize(path), 400)

    def test_under_limit_does_not_rotate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "small.log")
            logger = local_proxy.Logger(path, max_bytes=10000)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    logger.log("one")
            finally:
                logger.close()
            self.assertFalse(os.path.exists(path + ".1"))


class SSRFIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.origin = None
        self.proxy = None
        self.inproc = None

    def tearDown(self):
        if self.inproc is not None:
            self.inproc.stop()
        if self.proxy is not None:
            self.proxy.stop()
        if self.origin is not None:
            self.origin.close()

    def _start_origin(self, mode="http"):
        self.origin = OriginServer(mode=mode)
        return self.origin

    def _domains(self, text="doubleclick.net\n"):
        path = os.path.join(self.tmp.name, "test-domains.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def _start_proxy(self, extra_args=None):
        self.proxy = ProxyProcess(
            self.tmp.name, extra_args, domains=self._domains()
        )
        return self.proxy

    def _start_inproc(self, resolver, allow_private=False):
        self.inproc = InProcessProxy(
            self.tmp.name, "doubleclick.net\n", resolver=resolver,
            allow_private=allow_private,
        )
        return self.inproc

    def test_literal_loopback_connect_blocked_without_flag(self):
        origin = self._start_origin()
        proxy = self._start_proxy()
        sock = _connect(proxy.port)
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
        _wait_for_log(proxy.log, "BLOCK-IP CONNECT 127.0.0.1:%d" % origin.port)

    def test_literal_loopback_http_blocked_without_flag(self):
        origin = self._start_origin()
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
        self.assertIn(b"403", response)
        time.sleep(0.1)
        self.assertEqual(origin.accepted, 0)
        _wait_for_log(proxy.log, "BLOCK-IP HTTP 127.0.0.1")

    def test_rebound_allowlisted_name_blocked(self):
        origin = self._start_origin(mode="tunnel")
        proxy = self._start_inproc(resolver_to("127.0.0.1"))
        sock = _connect(proxy.port)
        try:
            sock.sendall(
                ("CONNECT blitz.gg:%d HTTP/1.1\r\n"
                 "Host: blitz.gg:%d\r\n\r\n" % (origin.port, origin.port)
                 ).encode("ascii")
            )
            response = _recv_all(sock)
        finally:
            sock.close()
        self.assertIn(b"403", response)
        time.sleep(0.1)
        self.assertEqual(origin.accepted, 0)
        _wait_for_log(proxy.log, "BLOCK-IP CONNECT blitz.gg")

    def test_dns_failure_responds_502(self):
        proxy = self._start_inproc(resolver_failing())
        sock = _connect(proxy.port)
        try:
            sock.sendall(
                b"CONNECT example.org:443 HTTP/1.1\r\n"
                b"Host: example.org:443\r\n\r\n"
            )
            response = _recv_all(sock)
        finally:
            sock.close()
        self.assertIn(b"502", response)
        _wait_for_log(proxy.log, "BLOCK-DNS CONNECT example.org:443")

    def test_empty_resolution_responds_502(self):
        proxy = self._start_inproc(resolver_to())
        sock = _connect(proxy.port)
        try:
            sock.sendall(
                b"CONNECT example.org:443 HTTP/1.1\r\n"
                b"Host: example.org:443\r\n\r\n"
            )
            response = _recv_all(sock)
        finally:
            sock.close()
        self.assertIn(b"502", response)
        _wait_for_log(proxy.log, "BLOCK-DNS CONNECT example.org:443")


class ProtocolIntegrationTests(unittest.TestCase):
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

    def _start_origin(self, mode="http"):
        self.origin = OriginServer(mode=mode)
        return self.origin

    def _start_proxy(self):
        self.proxy = ProxyProcess(
            self.tmp.name, ["--allow-private-targets", "--no-watch"]
        )
        return self.proxy

    def _send(self, proxy, payload):
        sock = _connect(proxy.port)
        try:
            sock.sendall(payload)
            return _recv_all(sock)
        finally:
            sock.close()

    def test_duplicate_content_length_is_400_and_never_connects(self):
        origin = self._start_origin()
        proxy = self._start_proxy()
        response = self._send(
            proxy,
            ("POST http://127.0.0.1:%d/x HTTP/1.1\r\n"
             "Host: 127.0.0.1:%d\r\n"
             "Content-Length: 0\r\n"
             "Content-Length: 0\r\n"
             "Connection: close\r\n\r\n" % (origin.port, origin.port)
             ).encode("ascii"),
        )
        self.assertIn(b"400", response)
        time.sleep(0.1)
        self.assertEqual(origin.accepted, 0)
        _wait_for_log(proxy.log, "BAD-REQUEST")

    def test_invalid_content_length_is_400(self):
        origin = self._start_origin()
        proxy = self._start_proxy()
        for value in ("abc", "-5"):
            response = self._send(
                proxy,
                ("POST http://127.0.0.1:%d/x HTTP/1.1\r\n"
                 "Host: 127.0.0.1:%d\r\n"
                 "Content-Length: %s\r\n"
                 "Connection: close\r\n\r\n" % (origin.port, origin.port, value)
                 ).encode("ascii"),
            )
            self.assertIn(b"400", response)
        self.assertEqual(origin.accepted, 0)

    def test_te_plus_content_length_is_400(self):
        origin = self._start_origin()
        proxy = self._start_proxy()
        response = self._send(
            proxy,
            ("POST http://127.0.0.1:%d/x HTTP/1.1\r\n"
             "Host: 127.0.0.1:%d\r\n"
             "Content-Length: 4\r\n"
             "Transfer-Encoding: chunked\r\n"
             "Connection: close\r\n\r\n" % (origin.port, origin.port)
             ).encode("ascii"),
        )
        self.assertIn(b"400", response)
        time.sleep(0.1)
        self.assertEqual(origin.accepted, 0)

    def test_duplicate_host_origin_form_is_400(self):
        origin = self._start_origin()
        proxy = self._start_proxy()
        response = self._send(
            proxy,
            ("GET /x HTTP/1.1\r\n"
             "Host: 127.0.0.1:%d\r\n"
             "Host: evil.example\r\n"
             "Connection: close\r\n\r\n" % origin.port
             ).encode("ascii"),
        )
        self.assertIn(b"400", response)
        time.sleep(0.1)
        self.assertEqual(origin.accepted, 0)

    def test_idn_host_matches_punycode_blocklist(self):
        filt = local_proxy.DomainFilter(["xn--exmple-cua.com"])
        self.assertTrue(filt.is_blocked("exämple.com"))

    def test_body_deadline_stops_slow_drip(self):
        handler = object.__new__(local_proxy.ProxyServer)

        class DripClient:
            def recv(self, n):
                time.sleep(0.02)
                return b"x"

        class Sink:
            def __init__(self):
                self.data = b""

            def sendall(self, chunk):
                self.data += chunk

        import threading as _th
        with self.assertRaises(TimeoutError):
            handler._forward_length(
                DripClient(), Sink(), b"", 100000, _th.Event(),
                deadline=time.monotonic() + 0.15,
            )

    def test_absolute_form_host_header_rewritten(self):
        origin = self._start_origin(mode="http")
        proxy = self._start_proxy()
        response = self._send(
            proxy,
            ("GET http://127.0.0.1:%d/x HTTP/1.1\r\n"
             "Host: evil.example\r\n"
             "Connection: close\r\n\r\n" % origin.port
             ).encode("ascii"),
        )
        self.assertIn(b"200 OK", response)
        self.assertIn(
            ("Host: 127.0.0.1:%d\r\n" % origin.port).encode("ascii"),
            origin.last_request,
        )
        self.assertNotIn(b"evil.example", origin.last_request)

    def test_chunked_request_body_forwarded_raw(self):
        origin = self._start_origin(mode="chunked-echo")
        proxy = self._start_proxy()
        sock = _connect(proxy.port)
        try:
            head = (
                "POST http://127.0.0.1:%d/upload HTTP/1.1\r\n"
                "Host: 127.0.0.1:%d\r\n"
                "Transfer-Encoding: chunked\r\n"
                "Connection: close\r\n\r\n" % (origin.port, origin.port)
            ).encode("ascii")
            sock.sendall(head + b"4\r\nWi")
            time.sleep(0.1)
            sock.sendall(b"ki\r\n5\r\npedia\r\n")
            time.sleep(0.1)
            sock.sendall(b"0\r\n\r\n")
            response = _recv_all(sock)
        finally:
            sock.close()
        self.assertIn(b"200 OK", response)
        expected = b"4\r\nWiki\r\n5\r\npedia\r\n0\r\n\r\n"
        self.assertIn(expected, origin.last_request)

    def test_bad_connect_authorities_are_400_not_dropped(self):
        proxy = self._start_proxy()
        bad_targets = [
            "example.com:abc",
            "example.com:-1",
            "example.com:0",
            "example.com:99999",
            "example.com:80junk",
            "::1:443",
            "[::1",
            "[::1]junk",
            "example.com:",
        ]
        for target in bad_targets:
            with self.subTest(target=target):
                response = self._send(
                    proxy,
                    ("CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n" % (target, target)).encode("ascii"),
                )
                self.assertIn(b"400 Bad Request", response)

    def test_bad_absolute_form_authorities_are_400(self):
        proxy = self._start_proxy()
        for target in (
            "http://127.0.0.1:99999/x",
            "http://127.0.0.1:abc/x",
            "http://[::1/x",
        ):
            with self.subTest(target=target):
                response = self._send(
                    proxy,
                    ("GET %s HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n" % target).encode("ascii"),
                )
                self.assertIn(b"400 Bad Request", response)

    def test_bad_host_header_authority_is_400(self):
        proxy = self._start_proxy()
        response = self._send(
            proxy,
            b"GET /x HTTP/1.1\r\nHost: example.com:99999\r\n\r\n",
        )
        self.assertIn(b"400 Bad Request", response)

    def test_hop_by_hop_headers_dropped_for_origin(self):
        origin = self._start_origin(mode="http")
        proxy = self._start_proxy()
        response = self._send(
            proxy,
            ("GET http://127.0.0.1:%d/x HTTP/1.1\r\n"
             "Host: 127.0.0.1:%d\r\n"
             "Connection: X-Secret-Hop, close\r\n"
             "X-Secret-Hop: leak\r\n"
             "X-Keep: yes\r\n"
             "Proxy-Connection: keep-alive\r\n\r\n" % (origin.port, origin.port)
             ).encode("ascii"),
        )
        self.assertIn(b"200 OK", response)
        forwarded = origin.last_request.lower()
        self.assertNotIn(b"x-secret-hop", forwarded)
        self.assertNotIn(b"leak", forwarded)
        self.assertNotIn(b"\r\nconnection:", forwarded)
        self.assertNotIn(b"proxy-connection", forwarded)
        self.assertIn(b"x-keep: yes", forwarded)

    def test_chunked_request_overshoot_is_truncated(self):
        origin = self._start_origin(mode="chunked-echo")
        proxy = self._start_proxy()
        sock = _connect(proxy.port)
        try:
            head = (
                "POST http://127.0.0.1:%d/upload HTTP/1.1\r\n"
                "Host: 127.0.0.1:%d\r\n"
                "Transfer-Encoding: chunked\r\n"
                "Connection: close\r\n\r\n" % (origin.port, origin.port)
            ).encode("ascii")
            sock.sendall(head + b"4\r\nWiki\r\n0\r\n\r\nOVERSHOOT")
            response = _recv_all(sock)
        finally:
            sock.close()
        self.assertIn(b"200 OK", response)
        self.assertIn(b"4\r\nWiki\r\n0\r\n\r\n", origin.last_request)
        self.assertNotIn(b"OVERSHOOT", origin.last_request)

    def test_identity_probe_and_pidfile(self):
        proxy = self._start_proxy()
        pidfile = os.path.join(self.tmp.name, "local-proxy.pid")
        with open(pidfile, encoding="ascii") as fh:
            self.assertEqual(int(fh.read().strip()), proxy.proc.pid)
        identity_path = os.path.join(self.tmp.name, "proxy-identity.txt")
        with open(identity_path, encoding="ascii") as fh:
            identity_port, nonce = fh.read().strip().split()
        self.assertEqual(int(identity_port), proxy.port)
        self.assertTrue(nonce)

        def probe(headers):
            sock = _connect(proxy.port)
            try:
                sock.sendall(
                    b"GET /blitznoads-identity HTTP/1.1\r\n"
                    b"Host: 127.0.0.1\r\n" + headers + b"Connection: close\r\n\r\n"
                )
                return _recv_all(sock)
            finally:
                sock.close()

        ok = probe(("X-BlitzNoAds-Nonce: %s\r\n" % nonce).encode("ascii"))
        self.assertIn(b"200", ok)
        self.assertIn(("X-BlitzNoAds-Nonce: %s" % nonce).encode("ascii"), ok)
        wrong = probe(b"X-BlitzNoAds-Nonce: wrongnonce\r\n")
        self.assertIn(b"403", wrong)
        self.assertNotIn(nonce.encode("ascii"), wrong)
        missing = probe(b"")
        self.assertIn(b"403", missing)

    def test_pidfile_and_identity_removed_on_clean_exit(self):
        proxy = ProxyProcess(
            self.tmp.name, ["--no-watch", "--max-seconds", "1.5"]
        )
        self.proxy = proxy
        pidfile = os.path.join(self.tmp.name, "local-proxy.pid")
        identity_path = os.path.join(self.tmp.name, "proxy-identity.txt")
        self.assertTrue(os.path.exists(pidfile))
        self.assertTrue(os.path.exists(identity_path))
        deadline = time.monotonic() + 10.0
        while proxy.proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertIsNotNone(proxy.proc.poll())
        self.assertFalse(os.path.exists(pidfile))
        self.assertFalse(os.path.exists(identity_path))

    def test_half_close_relays_late_origin_reply(self):
        origin = self._start_origin(mode="halfclose")
        proxy = self._start_proxy()
        sock = _connect(proxy.port)
        try:
            sock.sendall(
                ("CONNECT 127.0.0.1:%d HTTP/1.1\r\n"
                 "Host: 127.0.0.1:%d\r\n\r\n" % (origin.port, origin.port)
                 ).encode("ascii")
            )
            head, _rest = _recv_until(sock, b"\r\n\r\n")
            self.assertIn(b"200 Connection Established", head)
            sock.sendall(b"payload")
            sock.shutdown(socket.SHUT_WR)
            data = _recv_all(sock)
        finally:
            sock.close()
        self.assertIn(b"REPLIED:payload", data)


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


class BlitzAliveTests(unittest.TestCase):
    def test_blitzreal_counts_as_alive(self):
        rows = {"Blitz.exe": "", "BlitzReal.exe": '"BlitzReal.exe","4242","Console","1","100 K"\r\n'}
        with mock.patch.object(
            local_proxy, "_run_tasklist", side_effect=lambda args: rows[args[1].split(" eq ")[1]]
        ):
            self.assertTrue(local_proxy.blitz_alive())


class _ChunkSocket:
    """Fake upstream: hands out scripted chunks, then EOF."""

    def __init__(self, chunks):
        self.chunks = list(chunks)

    def recv(self, size):
        return self.chunks.pop(0) if self.chunks else b""


class _SinkSocket:
    def __init__(self):
        self.data = b""

    def sendall(self, chunk):
        self.data += chunk


class FramingRelayTests(unittest.TestCase):
    def _relay(self, chunks, method="GET"):
        upstream = _ChunkSocket(chunks)
        client = _SinkSocket()
        local_proxy.relay_response(
            upstream, client, 5.0, threading.Event(), method=method
        )
        return upstream, client

    def test_content_length_response_completes_without_eof(self):
        head = b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n"
        upstream, client = self._relay(
            [head + b"he", b"lloEXTRA", b"never-read"]
        )
        # Exactly the framed body is forwarded; the relay returns without
        # consuming further chunks (no waiting for EOF on keep-alive).
        self.assertEqual(client.data, head + b"hello")
        self.assertEqual(upstream.chunks, [b"never-read"])

    def test_content_length_zero_completes_after_headers(self):
        head = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
        upstream, client = self._relay([head, b"never-read"])
        self.assertEqual(client.data, head)
        self.assertEqual(upstream.chunks, [b"never-read"])

    def test_head_response_has_no_body(self):
        head = b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\n"
        upstream, client = self._relay([head + b"hello"], method="HEAD")
        self.assertEqual(client.data, head)
        self.assertEqual(upstream.chunks, [])

    def test_204_response_has_no_body(self):
        head = b"HTTP/1.1 204 No Content\r\nContent-Length: 5\r\n\r\n"
        _upstream, client = self._relay([head + b"hello"])
        self.assertEqual(client.data, head)

    def test_chunked_response_completes_at_terminal_chunk(self):
        head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        body = b"5\r\nhello\r\n0\r\n\r\n"
        upstream, client = self._relay([head + body[:4], body[4:], b"never-read"])
        self.assertEqual(client.data, head + body)
        self.assertEqual(upstream.chunks, [b"never-read"])

    def test_100_continue_then_final_response(self):
        first = b"HTTP/1.1 100 Continue\r\n\r\n"
        final = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
        _upstream, client = self._relay([first + final])
        self.assertEqual(client.data, first + final)

    def test_103_then_final_response_split_chunks(self):
        first = b"HTTP/1.1 103 Early Hints\r\nLink: </x.css>\r\n\r\n"
        final = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
        upstream, client = self._relay([first[:10], first[10:] + final, b"never"])
        self.assertEqual(client.data, first + final)
        self.assertEqual(upstream.chunks, [b"never"])

    def test_101_is_terminal_and_relays_until_eof(self):
        head = b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: ws\r\n\r\n"
        _upstream, client = self._relay([head + b"ab", b"cd"])
        self.assertEqual(client.data, head + b"abcd")

    def test_chunked_response_overshoot_is_truncated(self):
        head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
        body = b"5\r\nhello\r\n0\r\n\r\n"
        _upstream, client = self._relay([head + body + b"OVERSHOOT"])
        self.assertEqual(client.data, head + body)
        self.assertNotIn(b"OVERSHOOT", client.data)

    def test_unframed_response_relays_until_eof(self):
        head = b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n"
        _upstream, client = self._relay([head + b"ab", b"cd"])
        self.assertEqual(client.data, head + b"abcd")

    def test_tunnel_survives_idle_longer_than_timeout(self):
        client_relay, client_peer = socket.socketpair()
        upstream_relay, upstream_peer = socket.socketpair()
        shutdown = threading.Event()
        thread = threading.Thread(
            target=local_proxy.relay_tunnel,
            args=(client_relay, upstream_relay, 0.05, shutdown),
            daemon=True,
        )
        thread.start()
        try:
            # Idle for well past the old 0.05s tunnel timeout, then data
            # must still relay in both directions.
            time.sleep(0.3)
            upstream_peer.sendall(b"late-downstream")
            client_relay.settimeout(5.0)
            self.assertEqual(client_peer.recv(4096), b"late-downstream")
            client_peer.sendall(b"late-upstream")
            upstream_peer.settimeout(5.0)
            self.assertEqual(upstream_peer.recv(4096), b"late-upstream")
        finally:
            shutdown.set()
            for sock in (client_relay, client_peer, upstream_relay, upstream_peer):
                try:
                    sock.close()
                except OSError:
                    pass
            thread.join(timeout=3)


class AuthorityParserTests(unittest.TestCase):
    def test_valid_authorities(self):
        cases = [
            ("example.com", 80, ("example.com", 80)),
            ("example.com:8080", 80, ("example.com", 8080)),
            ("[::1]", 443, ("::1", 443)),
            ("[2001:db8::1]:8443", 443, ("2001:db8::1", 8443)),
            ("127.0.0.1:9000", 80, ("127.0.0.1", 9000)),
        ]
        for value, default, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(local_proxy.parse_authority(value, default), expected)
                self.assertEqual(local_proxy.split_host_port(value, default), expected)

    def test_invalid_authorities_rejected(self):
        cases = [
            "",
            "example.com:",
            "example.com:abc",
            "example.com:-1",
            "example.com:+80",
            "example.com:0",
            "example.com:65536",
            "example.com:99999",
            "example.com:80x",
            "example.com:80}junk",
            "::1:443",
            "2001:db8::1",
            "[::1",
            "::1]",
            "[::1]junk",
            "[::1]:80junk",
            "[]:80",
            "[not-an-ip]:80",
            "example.com/path",
            "user@example.com:80",
            "exam ple.com:80",
            ":80",
        ]
        for value in cases:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    local_proxy.parse_authority(value, 80)


class IdnaDomainTests(unittest.TestCase):
    def test_load_suffixes_idna_encodes_idn_rules(self):
        import make_pac
        exact, _wildcard, _exception = make_pac.load_suffixes()
        self.assertIn("xn--aroport-bya.ci", exact)
        self.assertIn("xn--55qx5d.cn", exact)
        self.assertTrue(make_pac.is_public_suffix("xn--aroport-bya.ci"))
        self.assertEqual(
            make_pac.registrable_domain("ads.xn--aroport-bya.ci"),
            "ads.xn--aroport-bya.ci",
        )
        self.assertEqual(
            make_pac.registrable_domain("ads.xn--55qx5d.cn"),
            "ads.xn--55qx5d.cn",
        )

    def test_proxy_domains_idna_encoded_and_reject_on_error(self):
        filt = local_proxy.DomainFilter(["münchen.de"])
        self.assertIn("xn--mnchen-3ya.de", filt.domains)
        self.assertTrue(filt.is_blocked("münchen.de"))
        self.assertTrue(filt.is_blocked("xn--mnchen-3ya.de"))
        self.assertTrue(filt.is_blocked("www.münchen.de"))


class LoggerStdoutTests(unittest.TestCase):
    def test_file_configured_stdout_only_handshake_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "proxy.log")
            logger = local_proxy.Logger(path)
            out = io.StringIO()
            try:
                with contextlib.redirect_stdout(out):
                    logger.log("ALLOW CONNECT example.com:443")
                    logger.log("PORT 12345")
            finally:
                logger.close()
            stdout = out.getvalue()
            self.assertNotIn("ALLOW CONNECT", stdout)
            self.assertIn("PORT 12345", stdout)
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            self.assertIn("ALLOW CONNECT example.com:443", text)
            self.assertIn("PORT 12345", text)

    def test_no_file_stdout_gets_all_lines(self):
        logger = local_proxy.Logger(None)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            logger.log("ALLOW CONNECT example.com:443")
        self.assertIn("ALLOW CONNECT example.com:443", out.getvalue())


if __name__ == "__main__":
    unittest.main()
