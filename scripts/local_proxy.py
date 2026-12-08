#!/usr/bin/env python3
"""Minimal loopback filtering proxy for the Blitz ad domain list.

Prototype behind ``launch_noads.ps1 -UseLocalProxy``. Blitz is started with
``--proxy-server=127.0.0.1:<port> --disable-quic`` instead of a PAC URL. Every
HTTP request and every ``CONNECT host:port`` is checked against the same domain
list the PAC uses; blocked hosts are answered with 403 and logged, allowed
hosts are relayed to the origin.

Design constraints:
  * stdlib only, Python >= 3.9
  * bind 127.0.0.1 only (never 0.0.0.0)
  * every read/connect/relay has a timeout and every loop has an exit condition
  * bounded client concurrency; excess connections get 503
  * fail-closed: if this process dies, Blitz has no network path

Usage:
    python local_proxy.py [--port 0] [--domains ../domains.txt]
                          [--log ../build/local-proxy.log] [--timeout 10]
                          [--max-seconds 43200] [--watch-pid PID]
                          [--watch-blitz] [--watch-interval 2]
                          [--startup-grace 30] [--no-watch]

Port 0 asks the OS for an ephemeral port; the chosen port is printed as
``PORT <n>`` on stdout (flushed) so a launcher can read it.
"""

from __future__ import annotations

import argparse
import csv
import io
import os
import select
import socket
import subprocess
import sys
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

import make_pac  # noqa: E402

LOOPBACK = "127.0.0.1"
DEFAULT_DOMAINS = os.path.join(ROOT, "domains.txt")
DEFAULT_LOG = os.path.join(ROOT, "build", "local-proxy.log")
ALLOWLIST = ("blitz.gg", "blitzapp.gg", "iesdev.com", "championselect.net")

MAX_HEADER_BYTES = 65536
MAX_BODY_BYTES = 10 * 1024 * 1024
MAX_CLIENTS = 64
RELAY_CHUNK = 65536
ACCEPT_TIMEOUT = 0.5
WATCH_POLL_DEFAULT = 2.0
STARTUP_GRACE_DEFAULT = 30.0
MAX_SECONDS_DEFAULT = 43200.0
TASKLIST_TIMEOUT = 10.0


def normalize_host(value: str) -> str:
    """Lowercase a host, strip brackets, an optional port and trailing dots."""
    host = value.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        if end != -1:
            host = host[1:end]
    elif host.count(":") == 1:
        name, _, port = host.rpartition(":")
        if port.isdigit():
            host = name
    return host.rstrip(".")


def split_host_port(value: str, default_port: int) -> tuple[str, int]:
    """Split ``host:port`` / ``[v6]:port``; default when no port is present."""
    value = value.strip()
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            raise ValueError("bad bracketed host: %s" % value)
        host = value[1:end]
        rest = value[end + 1:]
        if rest.startswith(":"):
            port = int(rest[1:])
        else:
            port = default_port
    elif ":" in value:
        host, _, port_text = value.rpartition(":")
        port = int(port_text) if port_text.isdigit() else default_port
    else:
        host = value
        port = default_port
    if not host or not 0 < port < 65536:
        raise ValueError("bad host/port: %s" % value)
    return host, port


def _suffix_match(host: str, entries) -> bool:
    if host in entries:
        return True
    labels = host.split(".")
    for index in range(1, len(labels)):
        if ".".join(labels[index:]) in entries:
            return True
    return False


class DomainFilter:
    """Block decision shared with the PAC's suffix/registrable-domain logic."""

    def __init__(self, domains, suffixes=None, allowlist=ALLOWLIST):
        self.suffixes = suffixes or make_pac.load_suffixes()
        self.domains = frozenset(make_pac._normalize_host(d) for d in domains)
        registrable = set()
        for domain in self.domains:
            try:
                registrable.add(make_pac.registrable_domain(domain, self.suffixes))
            except ValueError:
                continue
        self.registrable = frozenset(registrable)
        self.allowlist = frozenset(d.lower() for d in allowlist)

    @classmethod
    def from_file(cls, path: str) -> "DomainFilter":
        return cls(make_pac.load_domains(path))

    def is_blocked(self, host: str) -> bool:
        host = normalize_host(host)
        if not host:
            return False
        if _suffix_match(host, self.allowlist):
            return False
        if _suffix_match(host, self.domains):
            return True
        try:
            registrable = make_pac.registrable_domain(host, self.suffixes)
        except ValueError:
            return False
        return registrable in self.registrable


class Logger:
    """Append-only line logger shared by all handler threads."""

    def __init__(self, path: str | None):
        self.path = path
        self.lock = threading.Lock()
        self.fh = None
        if path:
            directory = os.path.dirname(os.path.abspath(path))
            if directory:
                os.makedirs(directory, exist_ok=True)
            self.fh = open(path, "a", encoding="utf-8", buffering=1)

    def log(self, message: str) -> None:
        line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), message)
        with self.lock:
            if self.fh:
                self.fh.write(line + "\n")
                self.fh.flush()
        try:
            print(line, flush=True)
        except OSError:
            pass

    def close(self) -> None:
        with self.lock:
            if self.fh:
                try:
                    self.fh.close()
                finally:
                    self.fh = None


class WatchState:
    """Track a watched process by liveness polls, with startup grace."""

    def __init__(self, alive, interval: float, startup_grace: float):
        self.alive = alive
        self.interval = max(0.01, interval)
        self.startup_grace = max(0.0, startup_grace)
        self.started = time.monotonic()
        self.last_poll = 0.0
        self.seen = False
        self.polls_gone = 0
        self.reason = ""

    def tick(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if now - self.last_poll < self.interval:
            return False
        self.last_poll = now
        alive = bool(self.alive())
        if alive:
            self.seen = True
            self.polls_gone = 0
            return False
        if not self.seen:
            if now - self.started >= self.startup_grace:
                self.reason = "watched process never appeared within startup grace"
                return True
            return False
        self.polls_gone += 1
        if should_exit(self.seen, False, self.polls_gone):
            self.reason = "watched process exited"
            return True
        return False


def should_exit(seen: bool, alive: bool, polls_gone: int) -> bool:
    """Pure lifecycle predicate used by WatchState and the tests.

    A process that was never seen is handled by the startup grace in
    WatchState; this predicate only decides the seen-then-gone transition.
    """
    if not seen:
        return False
    if alive:
        return False
    return polls_gone >= 2


def _run_tasklist(arguments: list[str]) -> str | None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            ["tasklist"] + arguments,
            capture_output=True,
            text=True,
            timeout=TASKLIST_TIMEOUT,
            creationflags=flags,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout


def _csv_rows(output: str | None):
    if not output:
        return []
    rows = []
    for row in csv.reader(io.StringIO(output)):
        if len(row) >= 2:
            rows.append(row)
    return rows


def pid_alive(pid: int) -> bool:
    rows = _csv_rows(_run_tasklist(["/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"]))
    return any(row[1].strip() == str(pid) for row in rows)


def blitz_alive() -> bool:
    rows = _csv_rows(
        _run_tasklist(["/FI", "IMAGENAME eq Blitz.exe", "/FO", "CSV", "/NH"])
    )
    return any(row[0].strip().lower() == "blitz.exe" for row in rows)


def make_alive_check(args) -> callable:
    if args.no_watch:
        return lambda: True
    if args.watch_blitz:
        return blitz_alive
    if args.watch_pid:
        return lambda: pid_alive(args.watch_pid)
    return lambda: True


def read_header(sock: socket.socket, limit: int = MAX_HEADER_BYTES):
    """Read through the first CRLFCRLF; return (head, bytes_after_header)."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            return data, b""
        data += chunk
        if len(data) > limit:
            raise ValueError("request header exceeds %d bytes" % limit)
    head, _, rest = data.partition(b"\r\n\r\n")
    return head, rest


def parse_request(head: bytes):
    lines = head.split(b"\r\n")
    request_line = lines[0].decode("latin-1").strip()
    parts = request_line.split()
    if len(parts) < 3:
        raise ValueError("bad request line")
    method, target, version = parts[0].upper(), parts[1], parts[2]
    headers = []
    for raw in lines[1:]:
        if not raw:
            continue
        name, _, value = raw.partition(b":")
        headers.append((name.decode("latin-1").strip(), value.decode("latin-1").strip()))
    return method, target, version, headers


def header_value(headers, wanted: str) -> str | None:
    wanted = wanted.lower()
    for name, value in headers:
        if name.lower() == wanted:
            return value
    return None


def content_length(headers) -> int:
    value = header_value(headers, "content-length")
    if not value:
        return 0
    try:
        return max(0, int(value))
    except ValueError:
        return 0


class ProxyServer:
    def __init__(self, domain_filter: DomainFilter, logger: Logger, port: int = 0,
                 timeout: float = 10.0, max_clients: int = MAX_CLIENTS):
        assert LOOPBACK == "127.0.0.1"
        self.domain_filter = domain_filter
        self.logger = logger
        self.timeout = timeout
        self.semaphore = threading.BoundedSemaphore(max_clients)
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind((LOOPBACK, port))
        assert self.listener.getsockname()[0] == LOOPBACK
        self.listener.listen(128)
        self.listener.settimeout(ACCEPT_TIMEOUT)
        self.port = self.listener.getsockname()[1]

    def close(self) -> None:
        try:
            self.listener.close()
        except OSError:
            pass

    def serve(self, shutdown: threading.Event, max_seconds: float, watch: WatchState | None = None) -> None:
        deadline = time.monotonic() + max_seconds if max_seconds > 0 else None
        try:
            while not shutdown.is_set():
                now = time.monotonic()
                if deadline is not None and now >= deadline:
                    self.logger.log("EXIT max-seconds reached")
                    break
                if watch is not None and watch.tick(now):
                    self.logger.log("EXIT %s" % watch.reason)
                    break
                try:
                    client, _addr = self.listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not self.semaphore.acquire(blocking=False):
                    self._send_simple(client, b"503 Service Unavailable", b"busy\n")
                    try:
                        client.close()
                    except OSError:
                        pass
                    continue
                thread = threading.Thread(
                    target=self._client_thread, args=(client, shutdown), daemon=True
                )
                thread.start()
        finally:
            shutdown.set()
            self.close()

    def _client_thread(self, client: socket.socket, shutdown: threading.Event) -> None:
        try:
            self.handle_client(client, shutdown)
        finally:
            try:
                client.close()
            except OSError:
                pass
            self.semaphore.release()

    def _send_simple(self, client: socket.socket, status: bytes, body: bytes
                     ) -> None:
        response = (
            b"HTTP/1.1 " + status + b"\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
            b"Connection: close\r\n\r\n" + body
        )
        try:
            client.sendall(response)
        except OSError:
            pass

    def handle_client(self, client: socket.socket, shutdown: threading.Event) -> None:
        upstream = None
        client.settimeout(self.timeout)
        try:
            head, rest = read_header(client)
            if not head:
                return
            method, target, version, headers = parse_request(head)
            if method == "CONNECT":
                self._handle_connect(client, target, shutdown, rest)
                return
            self._handle_http(client, method, target, version, headers, rest, shutdown)
        except (ValueError, OSError) as exc:
            self.logger.log("ERROR %s" % exc)
        finally:
            if upstream is not None:
                try:
                    upstream.close()
                except OSError:
                    pass

    def _handle_connect(self, client: socket.socket, target: str,
                        shutdown: threading.Event, rest: bytes) -> None:
        host, port = split_host_port(target, 443)
        shown = normalize_host(host)
        if self.domain_filter.is_blocked(host):
            self.logger.log("BLOCK CONNECT %s:%d" % (shown, port))
            try:
                client.sendall(
                    b"HTTP/1.1 403 Forbidden\r\n"
                    b"Content-Length: 0\r\n"
                    b"Connection: close\r\n\r\n"
                )
            except OSError:
                pass
            return
        self.logger.log("ALLOW CONNECT %s:%d" % (shown, port))
        upstream = socket.create_connection((host, port), timeout=self.timeout)
        try:
            upstream.settimeout(self.timeout)
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            relay_tunnel(client, upstream, self.timeout, shutdown)
        finally:
            try:
                upstream.close()
            except OSError:
                pass

    def _handle_http(self, client: socket.socket, method: str, target: str,
                     version: str, headers, rest: bytes,
                     shutdown: threading.Event) -> None:
        parsed = urllib.parse.urlsplit(target)
        if parsed.scheme and parsed.netloc:
            host = parsed.hostname or ""
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
        else:
            host_header = header_value(headers, "host")
            if not host_header:
                self._send_simple(client, b"400 Bad Request", b"missing Host\n")
                return
            host, port = split_host_port(host_header, 80)
            path = target

        shown = normalize_host(host)
        if self.domain_filter.is_blocked(host):
            self.logger.log("BLOCK HTTP %s" % shown)
            self._send_simple(client, b"403 Forbidden", b"403 Forbidden\n")
            return

        self.logger.log("ALLOW HTTP %s" % shown)
        upstream = socket.create_connection((host, port), timeout=self.timeout)
        try:
            upstream.settimeout(self.timeout)
            request_line = "%s %s %s\r\n" % (method, path, version)
            forwarded = [request_line.encode("latin-1")]
            for name, value in headers:
                if name.lower() in ("proxy-connection", "proxy-authorization"):
                    continue
                forwarded.append(("%s: %s\r\n" % (name, value)).encode("latin-1"))
            forwarded.append(b"\r\n")
            upstream.sendall(b"".join(forwarded))

            length = content_length(headers)
            if length > MAX_BODY_BYTES:
                raise ValueError("request body too large")
            if length:
                remaining = length
                if rest:
                    piece = rest[:remaining]
                    upstream.sendall(piece)
                    remaining -= len(piece)
                while remaining > 0 and not shutdown.is_set():
                    chunk = client.recv(min(RELAY_CHUNK, remaining))
                    if not chunk:
                        break
                    upstream.sendall(chunk)
                    remaining -= len(chunk)
            relay_response(upstream, client, self.timeout, shutdown)
        finally:
            try:
                upstream.close()
            except OSError:
                pass


def relay_tunnel(client: socket.socket, upstream: socket.socket, timeout: float,
                 shutdown: threading.Event) -> None:
    """Bidirectional relay bounded by idle timeout and the shutdown event."""
    sockets = [client, upstream]
    last_activity = time.monotonic()
    while not shutdown.is_set():
        if time.monotonic() - last_activity > timeout:
            return
        try:
            readable, _, _ = select.select(sockets, [], [], ACCEPT_TIMEOUT)
        except OSError:
            return
        if not readable:
            continue
        for source in readable:
            destination = upstream if source is client else client
            try:
                chunk = source.recv(RELAY_CHUNK)
            except socket.timeout:
                continue
            except OSError:
                return
            if not chunk:
                return
            last_activity = time.monotonic()
            try:
                destination.sendall(chunk)
            except OSError:
                return


def relay_response(upstream: socket.socket, client: socket.socket, timeout: float,
                   shutdown: threading.Event) -> None:
    """Relay an HTTP response until EOF or an idle timeout."""
    while not shutdown.is_set():
        try:
            chunk = upstream.recv(RELAY_CHUNK)
        except socket.timeout:
            return
        except OSError:
            return
        if not chunk:
            return
        try:
            client.sendall(chunk)
        except OSError:
            return


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Loopback ad-filtering proxy prototype")
    ap.add_argument("--domains", default=DEFAULT_DOMAINS)
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--max-seconds", type=float, default=MAX_SECONDS_DEFAULT)
    ap.add_argument("--watch-pid", type=int, default=0)
    ap.add_argument("--watch-blitz", action="store_true")
    ap.add_argument("--watch-interval", type=float, default=WATCH_POLL_DEFAULT)
    ap.add_argument("--startup-grace", type=float, default=STARTUP_GRACE_DEFAULT)
    ap.add_argument("--no-watch", action="store_true")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        domain_filter = DomainFilter.from_file(args.domains)
    except (OSError, ValueError) as exc:
        print("ERROR: cannot load domains: %s" % exc, file=sys.stderr)
        return 1

    logger = Logger(args.log)
    shutdown = threading.Event()
    watch = None
    if not args.no_watch and (args.watch_pid or args.watch_blitz):
        watch = WatchState(
            make_alive_check(args), args.watch_interval, args.startup_grace
        )

    try:
        server = ProxyServer(
            domain_filter, logger, port=args.port, timeout=args.timeout
        )
    except OSError as exc:
        logger.log("ERROR cannot bind %s:%s: %s" % (LOOPBACK, args.port, exc))
        logger.close()
        return 1

    print("PORT %d" % server.port, flush=True)
    logger.log("LISTEN %s:%d domains=%d" % (LOOPBACK, server.port, len(domain_filter.domains)))
    try:
        server.serve(shutdown, args.max_seconds, watch)
    except KeyboardInterrupt:
        logger.log("EXIT interrupt")
    finally:
        shutdown.set()
        server.close()
        logger.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
