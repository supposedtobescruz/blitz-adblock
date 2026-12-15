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
                          [--allow-private-targets]

Port 0 asks the OS for an ephemeral port; the chosen port is printed as
``PORT <n>`` on stdout (flushed) so a launcher can read it.

SSRF guard: after the name-level decision, every target host is resolved (IP
literals are used directly) and every resolved address is rejected when it is
loopback, private, link-local, multicast, reserved or unspecified. The proxy
then connects to the validated IP literal, never to the name. An allowlisted
name still goes through the IP check: the name allowlist is an ad-filter
exception, not an SSRF exception. ``--allow-private-targets`` disables that
check and exists for hermetic tests only; the production launcher never passes
it.
"""

from __future__ import annotations

import argparse
import csv
import io
import ipaddress
import os
import select
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

import logutil  # noqa: E402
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


def _parse_port_text(port_text: str, whole: str) -> int:
    if not port_text or any(ch not in "0123456789" for ch in port_text):
        raise ValueError("bad port in authority: %s" % whole)
    port = int(port_text)
    if not 0 < port < 65536:
        raise ValueError("bad port in authority: %s" % whole)
    return port


def parse_authority(value: str, default_port: int) -> tuple[str, int]:
    """Strictly parse ``host[:port]`` / ``[v6][:port]`` authority.

    This is the single authority parser for CONNECT targets, Host headers and
    absolute-form URLs. Trailing garbage, a non-digit/negative/empty port,
    unbracketed IPv6, malformed brackets and path/query/fragment/userinfo
    characters all raise ValueError; callers turn that into a 400 response.
    """
    value = value.strip()
    if not value:
        raise ValueError("empty authority")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise ValueError("bad authority: %s" % value)
    if any(ch in value for ch in "/?#@"):
        raise ValueError("bad authority: %s" % value)
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            raise ValueError("bad bracketed host: %s" % value)
        host = value[1:end]
        rest = value[end + 1:]
        if not host or "[" in host or "]" in host:
            raise ValueError("bad bracketed host: %s" % value)
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            raise ValueError("bad bracketed IPv6 host: %s" % value)
        if not rest:
            return host, default_port
        if rest.startswith(":"):
            return host, _parse_port_text(rest[1:], value)
        raise ValueError("bad authority: %s" % value)
    if "[" in value or "]" in value:
        raise ValueError("bad authority: %s" % value)
    if value.count(":") > 1:
        raise ValueError("unbracketed IPv6 authority: %s" % value)
    if ":" in value:
        host, _, port_text = value.rpartition(":")
        port = _parse_port_text(port_text, value)
    else:
        host = value
        port = default_port
    if not host or not 0 < port < 65536:
        raise ValueError("bad host/port: %s" % value)
    return host, port


def split_host_port(value: str, default_port: int) -> tuple[str, int]:
    """Backward-compatible alias for :func:`parse_authority`."""
    return parse_authority(value, default_port)


def _idna_host(value: str) -> str | None:
    """IDNA-encode each label; None (reject) when a label cannot encode."""
    encoded = []
    for label in value.split("."):
        if not label:
            return None
        try:
            encoded.append(label.encode("idna").decode("ascii"))
        except (UnicodeError, ValueError):
            return None
    return ".".join(encoded) if encoded else None


def _suffix_match(host: str, entries) -> bool:
    if host in entries:
        return True
    labels = host.split(".")
    for index in range(1, len(labels)):
        if ".".join(labels[index:]) in entries:
            return True
    return False


def load_proxy_domains(path: str) -> list[str]:
    """Read the domain file with proxy-filter semantics.

    ``make_pac.load_domains`` deliberately rejects IP literals and public
    suffixes because PAC generation collapses them away. The proxy filter is
    different: exact/suffix/registrable matching makes an IP literal or a bare
    suffix a legitimate entry, so this loader only strips comments, blank
    lines, whitespace, trailing dots and letter case, and drops duplicates.
    """
    seen = set()
    domains = []
    with open(path, encoding="utf-8-sig") as fh:
        for line in fh:
            raw = line.strip()
            if not raw or raw.startswith("#"):
                continue
            domain = raw.lower().rstrip(".")
            if not domain or any(ch.isspace() for ch in domain):
                continue
            encoded = _idna_host(domain)
            if encoded is None:
                continue
            domain = encoded
            if domain not in seen:
                seen.add(domain)
                domains.append(domain)
    return domains


class DomainFilter:
    """Block decision shared with the PAC's suffix/registrable-domain logic."""

    def __init__(self, domains, suffixes=None, allowlist=ALLOWLIST):
        self.suffixes = suffixes or make_pac.load_suffixes()
        encoded_domains = set()
        for domain in domains:
            encoded = _idna_host(make_pac._normalize_host(domain))
            if encoded is not None:
                encoded_domains.add(encoded)
        self.domains = frozenset(encoded_domains)
        registrable = set()
        for domain in self.domains:
            try:
                registrable.add(make_pac.registrable_domain(domain, self.suffixes))
            except ValueError:
                continue
        self.registrable = frozenset(registrable)
        encoded_allowlist = set()
        for entry in allowlist:
            encoded = _idna_host(make_pac._normalize_host(entry))
            if encoded is not None:
                encoded_allowlist.add(encoded)
        self.allowlist = frozenset(encoded_allowlist)

    @classmethod
    def from_file(cls, path: str) -> "DomainFilter":
        return cls(load_proxy_domains(path))

    def is_blocked(self, host: str) -> bool:
        host = normalize_host(host)
        if not host:
            return False
        try:
            host = host.encode("idna").decode("ascii")
        except (UnicodeError, ValueError):
            return True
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
    """Append-only line logger shared by all handler threads.

    The log is rotated through :func:`logutil.rotate_log` before an append once
    it grew past ``max_bytes`` (1 MB by default). Rotation closes the handle
    first so Windows can rename the file.
    """

    def __init__(self, path: str | None, max_bytes: int = logutil.DEFAULT_MAX_BYTES):
        self.path = path
        self.max_bytes = max_bytes
        self.lock = threading.Lock()
        self.fh = None
        if path:
            directory = os.path.dirname(os.path.abspath(path))
            if directory:
                os.makedirs(directory, exist_ok=True)
            self.fh = open(path, "a", encoding="utf-8", buffering=1)

    def _rotate_if_needed(self) -> None:
        if not self.fh or not self.path:
            return
        try:
            if os.path.getsize(self.path) <= self.max_bytes:
                return
        except OSError:
            return
        try:
            self.fh.close()
        except OSError:
            pass
        try:
            logutil.rotate_log(self.path, self.max_bytes)
        finally:
            try:
                self.fh = open(self.path, "a", encoding="utf-8", buffering=1)
            except OSError:
                self.fh = None

    def log(self, message: str) -> None:
        line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), message)
        file_configured = False
        with self.lock:
            self._rotate_if_needed()
            if self.fh:
                file_configured = True
                try:
                    self.fh.write(line + "\n")
                    self.fh.flush()
                except OSError:
                    pass
        # With a log file configured, stdout is the launcher handshake channel:
        # only PORT lines may go there (the launcher parses "PORT <n>" from the
        # redirected stdout file, which must not also accumulate every log
        # line). Without a file, stdout stays the log sink.
        if file_configured and not message.startswith("PORT "):
            return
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
    # The IFEO wrapper runs the real exe as BlitzReal.exe, so the watcher must
    # accept both names or it kills the proxy while Blitz is still running.
    for name in ("Blitz.exe", "BlitzReal.exe"):
        rows = _csv_rows(
            _run_tasklist(["/FI", "IMAGENAME eq %s" % name, "/FO", "CSV", "/NH"])
        )
        if any(row[0].strip().lower() == name.lower() for row in rows):
            return True
    return False


def make_alive_check(args) -> callable:
    if args.no_watch:
        return lambda: True
    if args.watch_blitz:
        return blitz_alive
    if args.watch_pid:
        return lambda: pid_alive(args.watch_pid)
    return lambda: True


def read_header(sock: socket.socket, limit: int = MAX_HEADER_BYTES,
                deadline: float | None = None, clock=time.monotonic):
    """Read through the first CRLFCRLF; return (head, bytes_after_header).

    ``deadline`` is an absolute ``time.monotonic`` value; a client that drips
    header bytes without ever finishing is cut off instead of holding the
    handler forever. ``clock`` is injectable for tests.
    """
    data = b""
    while b"\r\n\r\n" not in data:
        if deadline is not None:
            remaining = deadline - clock()
            if remaining <= 0:
                raise TimeoutError("header read deadline exceeded")
            try:
                sock.settimeout(remaining)
            except OSError:
                pass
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
    """Return the single Content-Length value or raise ValueError.

    More than one Content-Length header, or a non-numeric/negative value, is a
    request-smuggling ambiguity: the caller answers 400 and closes.
    """
    values = [value for name, value in headers if name.lower() == "content-length"]
    if not values:
        return 0
    if len(values) > 1:
        raise ValueError("duplicate Content-Length headers")
    text = values[0].strip()
    if not text.isdigit():
        raise ValueError("invalid Content-Length: %r" % values[0])
    return int(text)


def body_is_chunked(headers) -> bool:
    values = [value for name, value in headers if name.lower() == "transfer-encoding"]
    if not values:
        return False
    tokens = [token.strip().lower() for value in values for token in value.split(",")]
    return "chunked" in tokens


class TargetResolutionError(Exception):
    """The target host did not resolve to at least one address."""


class BlockedTargetError(Exception):
    """A resolved target address is in a range the proxy refuses to reach."""

    def __init__(self, ip: str):
        super().__init__(ip)
        self.ip = ip


def ip_is_blocked(value) -> bool:
    """True for loopback/private/link-local/multicast/reserved/unspecified IPs.

    IPv4-mapped IPv6 addresses are unwrapped first so ``::ffff:127.0.0.1``
    cannot slip past the loopback check.
    """
    address = value
    if not isinstance(address, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        address = ipaddress.ip_address(str(value).strip("[]"))
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return bool(
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def first_blocked_ip(ips):
    """Pure IP decision shared by the proxy and the tests.

    Returns the first blocked IP as text, or None when every address is
    acceptable. Unparseable text fails closed (treated as blocked).
    """
    for value in ips:
        try:
            blocked = ip_is_blocked(value)
        except ValueError:
            return str(value)
        if blocked:
            return str(value)
    return None


def ip_literal(host: str):
    try:
        return ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None


def _system_resolver(host: str, port: int, timeout: float):
    """Resolve ``host`` to ``(family, ip)`` pairs with a bounded wait.

    ``socket.getaddrinfo`` has no timeout parameter, so the call runs in a
    helper thread and the join bounds the client thread's wait.
    """
    result = {}

    def work():
        try:
            result["infos"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except BaseException as exc:  # re-raised in the caller's thread
            result["error"] = exc

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TargetResolutionError("resolver timeout after %.1fs" % timeout)
    if "error" in result:
        raise TargetResolutionError(str(result["error"]))
    return [(info[0], info[4][0]) for info in result.get("infos", [])]


def resolve_target_ips(host: str, port: int, timeout: float, resolver=None):
    """Return IP strings for ``host``; IP literals bypass the resolver."""
    literal = ip_literal(host)
    if literal is not None:
        return [str(literal)]
    resolve = resolver or _system_resolver
    try:
        pairs = list(resolve(host, port, timeout))
    except TargetResolutionError:
        raise
    except (socket.gaierror, socket.timeout, OSError, ValueError) as exc:
        raise TargetResolutionError(str(exc)) from exc
    ips = []
    for _family, ip in pairs:
        text = str(ip).strip("[]")
        if text and text not in ips:
            ips.append(text)
    if not ips:
        raise TargetResolutionError("empty address list for %s" % host)
    return ips


def validated_target_ips(host: str, port: int, timeout: float, resolver=None,
                         allow_private: bool = False):
    """Resolve and validate a target, returning IP strings safe to connect to.

    The name-level allowlist is not consulted here on purpose: an allowlisted
    name still must not resolve into loopback/private space.
    """
    ips = resolve_target_ips(host, port, timeout, resolver)
    if allow_private:
        return ips
    blocked = first_blocked_ip(ips)
    if blocked is not None:
        raise BlockedTargetError(blocked)
    return ips


def connect_validated(ips, port: int, timeout: float) -> socket.socket:
    """Connect to the first validated IP that accepts the connection."""
    last_error = None
    for ip in ips:
        try:
            return socket.create_connection((ip, port), timeout=timeout)
        except OSError as exc:
            last_error = exc
    raise last_error or OSError("no validated address to connect")


def absolute_host_header(parsed, host: str, port: int) -> str:
    """Rebuild the Host value from the absolute-form URL."""
    shown = host
    if ":" in host and not host.startswith("["):
        shown = "[%s]" % host
    default_port = 443 if parsed.scheme == "https" else 80
    try:
        explicit_port = parsed.port
    except ValueError:
        explicit_port = port
    if explicit_port is not None and port != default_port:
        return "%s:%d" % (shown, port)
    return shown


class ChunkedTracker:
    """Detect the end of a chunked body while forwarding raw bytes untouched.

    It only parses enough framing to know when the terminal chunk and its
    trailer section ended; the proxy forwards the original bytes as-is.
    """

    def __init__(self):
        self.buf = b""
        self.state = "size"
        self.remaining = 0
        self.done = False
        self.total_fed = 0
        self.end_offset = None

    def feed(self, data: bytes) -> bool:
        self.total_fed += len(data)
        self.buf += data
        self._advance()
        if self.done and self.end_offset is None:
            # Bytes still in buf were never parsed: everything before them
            # (already removed from buf) is the consumed prefix.
            self.end_offset = self.total_fed - len(self.buf)
        return self.done

    def _advance(self) -> None:
        while not self.done:
            if self.state == "size":
                index = self.buf.find(b"\r\n")
                if index == -1:
                    if len(self.buf) > 8192:
                        raise ValueError("chunk size line too long")
                    return
                line = self.buf[:index].strip()
                self.buf = self.buf[index + 2:]
                size_text = line.split(b";", 1)[0].strip()
                try:
                    size = int(size_text, 16)
                except ValueError:
                    raise ValueError("invalid chunk size: %r" % size_text)
                if size < 0:
                    raise ValueError("negative chunk size")
                self.remaining = size
                self.state = "data" if size else "trailers"
            elif self.state == "data":
                take = min(len(self.buf), self.remaining)
                self.buf = self.buf[take:]
                self.remaining -= take
                if self.remaining:
                    return
                if len(self.buf) < 2:
                    return
                if self.buf[:2] != b"\r\n":
                    raise ValueError("invalid chunk terminator")
                self.buf = self.buf[2:]
                self.state = "size"
            else:
                index = self.buf.find(b"\r\n")
                if index == -1:
                    if len(self.buf) > 8192:
                        raise ValueError("trailer section too long")
                    return
                if index == 0:
                    self.buf = self.buf[2:]
                    self.done = True
                    return
                self.buf = self.buf[index + 2:]


class ProxyServer:
    def __init__(self, domain_filter: DomainFilter, logger: Logger, port: int = 0,
                 timeout: float = 10.0, max_clients: int = MAX_CLIENTS,
                 resolver=None, allow_private_targets: bool = False,
                 identity_nonce: str | None = None):
        assert LOOPBACK == "127.0.0.1"
        self.domain_filter = domain_filter
        self.logger = logger
        self.timeout = timeout
        self.resolver = resolver
        self.allow_private_targets = allow_private_targets
        self.identity_nonce = identity_nonce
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
            deadline = time.monotonic() + self.timeout
            head, rest = read_header(client, deadline=deadline)
            client.settimeout(self.timeout)
            if not head:
                return
            method, target, version, headers = parse_request(head)
            if self.identity_nonce and method == "GET" and target.split("?", 1)[0] == "/blitznoads-identity":
                self._handle_identity(client, headers)
                return
            if method == "CONNECT":
                self._handle_connect(client, target, shutdown, rest)
                return
            self._handle_http(client, method, target, version, headers, rest, shutdown)
        except TimeoutError as exc:
            self.logger.log("TIMEOUT %s" % exc)
        except (ValueError, OSError) as exc:
            self.logger.log("ERROR %s" % exc)
        finally:
            if upstream is not None:
                try:
                    upstream.close()
                except OSError:
                    pass

    def _handle_identity(self, client: socket.socket, headers) -> None:
        nonce = header_value(headers, "x-blitznoads-nonce")
        if nonce is None or nonce != self.identity_nonce:
            self._send_simple(client, b"403 Forbidden", b"403 Forbidden\n")
            self.logger.log("IDENTITY REJECT")
            return
        body = b"ok\n"
        response = (
            b"HTTP/1.1 200 OK\r\n"
            b"X-BlitzNoAds-Nonce: " + self.identity_nonce.encode("ascii", "ignore") + b"\r\n"
            b"Content-Type: text/plain; charset=utf-8\r\n"
            b"Content-Length: " + str(len(body)).encode("ascii") + b"\r\n"
            b"Connection: close\r\n\r\n" + body
        )
        try:
            client.sendall(response)
        except OSError:
            pass
        self.logger.log("IDENTITY OK")

    def _validated_ips(self, host: str, port: int):
        # Name allowlist is an ad-filter exception only; this IP validation runs
        # for every target, allowlisted names included.
        return validated_target_ips(
            host, port, self.timeout, self.resolver, self.allow_private_targets
        )

    def _handle_connect(self, client: socket.socket, target: str,
                        shutdown: threading.Event, rest: bytes) -> None:
        try:
            host, port = parse_authority(target, 443)
        except ValueError as exc:
            self.logger.log("BAD-REQUEST CONNECT %s" % exc)
            self._send_simple(client, b"400 Bad Request", b"bad authority\n")
            return
        shown = normalize_host(host)
        if self.domain_filter.is_blocked(host):
            self.logger.log("BLOCK CONNECT %s:%d" % (shown, port))
            self._send_simple(client, b"403 Forbidden", b"403 Forbidden\n")
            return
        try:
            ips = self._validated_ips(host, port)
        except TargetResolutionError as exc:
            self.logger.log("BLOCK-DNS CONNECT %s:%d %s" % (shown, port, exc))
            self._send_simple(client, b"502 Bad Gateway", b"dns failure\n")
            return
        except BlockedTargetError as exc:
            self.logger.log("BLOCK-IP CONNECT %s:%d %s" % (shown, port, exc.ip))
            self._send_simple(client, b"403 Forbidden", b"403 Forbidden\n")
            return
        self.logger.log("ALLOW CONNECT %s:%d ip=%s" % (shown, port, ",".join(ips)))
        upstream = connect_validated(ips, port, self.timeout)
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
        try:
            parsed = urllib.parse.urlsplit(target)
        except ValueError as exc:
            self.logger.log("BAD-REQUEST %s" % exc)
            self._send_simple(client, b"400 Bad Request", b"bad target\n")
            return
        absolute = bool(parsed.scheme and parsed.netloc)
        if absolute:
            default_port = 443 if parsed.scheme.lower() == "https" else 80
            authority = parsed.netloc.rsplit("@", 1)[-1]
            try:
                host, port = parse_authority(authority, default_port)
            except ValueError as exc:
                self.logger.log("BAD-REQUEST %s" % exc)
                self._send_simple(client, b"400 Bad Request", b"bad target\n")
                return
            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            if not host:
                self._send_simple(client, b"400 Bad Request", b"bad target\n")
                return
        else:
            if sum(1 for name, _ in headers if name.lower() == "host") > 1:
                self._send_simple(client, b"400 Bad Request", b"duplicate Host\n")
                return
            host_header = header_value(headers, "host")
            if not host_header:
                self._send_simple(client, b"400 Bad Request", b"missing Host\n")
                return
            try:
                host, port = parse_authority(host_header, 80)
            except ValueError as exc:
                self.logger.log("BAD-REQUEST %s" % exc)
                self._send_simple(client, b"400 Bad Request", b"bad authority\n")
                return
            path = target

        try:
            chunked = body_is_chunked(headers)
            if chunked and any(name.lower() == "content-length" for name, _ in headers):
                raise ValueError("both Transfer-Encoding and Content-Length present")
            length = 0 if chunked else content_length(headers)
        except ValueError as exc:
            self.logger.log("BAD-REQUEST %s" % exc)
            self._send_simple(client, b"400 Bad Request", b"bad request framing\n")
            return
        if length > MAX_BODY_BYTES:
            self.logger.log("BAD-REQUEST body too large")
            self._send_simple(client, b"400 Bad Request", b"body too large\n")
            return

        shown = normalize_host(host)
        if self.domain_filter.is_blocked(host):
            self.logger.log("BLOCK HTTP %s" % shown)
            self._send_simple(client, b"403 Forbidden", b"403 Forbidden\n")
            return

        try:
            ips = self._validated_ips(host, port)
        except TargetResolutionError as exc:
            self.logger.log("BLOCK-DNS HTTP %s %s" % (shown, exc))
            self._send_simple(client, b"502 Bad Gateway", b"dns failure\n")
            return
        except BlockedTargetError as exc:
            self.logger.log("BLOCK-IP HTTP %s %s" % (shown, exc.ip))
            self._send_simple(client, b"403 Forbidden", b"403 Forbidden\n")
            return

        self.logger.log("ALLOW HTTP %s ip=%s" % (shown, ",".join(ips)))
        upstream = connect_validated(ips, port, self.timeout)
        try:
            upstream.settimeout(self.timeout)
            request_line = "%s %s %s\r\n" % (method, path, version)
            forwarded = [request_line.encode("latin-1")]
            hop_headers = {"connection", "proxy-connection", "proxy-authorization"}
            for name, value in headers:
                if name.lower() == "connection":
                    for token in value.split(","):
                        token = token.strip().lower()
                        if token:
                            hop_headers.add(token)
            for name, value in headers:
                lower = name.lower()
                if lower in hop_headers:
                    continue
                if absolute and lower == "host":
                    continue
                forwarded.append(("%s: %s\r\n" % (name, value)).encode("latin-1"))
            if absolute:
                forwarded.append(
                    ("Host: %s\r\n" % absolute_host_header(parsed, host, port)
                     ).encode("latin-1")
                )
            forwarded.append(b"\r\n")
            upstream.sendall(b"".join(forwarded))

            body_deadline = time.monotonic() + max(30.0, self.timeout * 6)
            if chunked:
                self._forward_chunked(client, upstream, rest, shutdown, body_deadline)
            elif length:
                self._forward_length(client, upstream, rest, length, shutdown, body_deadline)
            relay_response(upstream, client, self.timeout, shutdown, method=method)
        finally:
            try:
                upstream.close()
            except OSError:
                pass

    def _forward_length(self, client: socket.socket, upstream: socket.socket,
                        rest: bytes, length: int,
                        shutdown: threading.Event, deadline: float | None = None) -> None:
        remaining = length
        if rest:
            piece = rest[:remaining]
            upstream.sendall(piece)
            remaining -= len(piece)
        while remaining > 0 and not shutdown.is_set():
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError("body read deadline exceeded")
            chunk = client.recv(min(RELAY_CHUNK, remaining))
            if not chunk:
                break
            upstream.sendall(chunk)
            remaining -= len(chunk)

    def _forward_chunked(self, client: socket.socket, upstream: socket.socket,
                         rest: bytes, shutdown: threading.Event,
                         deadline: float | None = None) -> None:
        """Forward chunked request bytes as-is until the terminal chunk.

        The body is not decoded; the tracker only detects its end. The already
        buffered ``rest`` after the headers goes first, then bounded recv
        chunks, with a hard total cap shared with Content-Length bodies.
        """
        tracker = ChunkedTracker()
        total = 0

        def forward(data: bytes) -> bool:
            nonlocal total
            base = tracker.total_fed
            try:
                done = tracker.feed(data)
            except ValueError:
                upstream.sendall(data)
                raise
            piece = data
            if done:
                allowed = tracker.end_offset - base if tracker.end_offset is not None else len(data)
                piece = data[:max(0, allowed)]
            total += len(piece)
            if total > MAX_BODY_BYTES:
                raise ValueError("chunked body exceeds %d bytes" % MAX_BODY_BYTES)
            if piece:
                upstream.sendall(piece)
            return done

        if rest and forward(rest):
            return
        while not shutdown.is_set():
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError("chunked body deadline exceeded")
            chunk = client.recv(RELAY_CHUNK)
            if not chunk:
                raise ValueError("client closed before the terminal chunk")
            if forward(chunk):
                return


def _shutdown_write(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def relay_tunnel(client: socket.socket, upstream: socket.socket, timeout: float,
                 shutdown: threading.Event) -> None:
    """Bidirectional relay with half-close support.

    EOF from one side shuts down the write half of the other side and keeps
    relaying the opposite direction until it also ends, then both sockets are
    left to the caller to close. An established tunnel has NO idle timeout:
    ``timeout`` is kept in the signature for caller compatibility but is not
    applied here, because a CONNECT tunnel idle for minutes (a parked HTTPS
    connection) is normal and must not be torn down. The relay ends only on
    shutdown, a socket error, or EOF in both directions.
    """
    sockets = [client, upstream]
    readable = {client: True, upstream: True}
    while not shutdown.is_set():
        active = [sock for sock in sockets if readable[sock]]
        if not active:
            break
        try:
            ready, _, _ = select.select(active, [], [], ACCEPT_TIMEOUT)
        except OSError:
            break
        if not ready:
            continue
        for source in ready:
            destination = upstream if source is client else client
            try:
                chunk = source.recv(RELAY_CHUNK)
            except socket.timeout:
                continue
            except OSError:
                readable[source] = False
                _shutdown_write(destination)
                continue
            if not chunk:
                readable[source] = False
                _shutdown_write(destination)
                continue
            try:
                destination.sendall(chunk)
            except OSError:
                readable[source] = False
                _shutdown_write(destination)


def _parse_response_head(head: bytes):
    """Return (status, headers) for a response head; (0, []) when unparsable."""
    lines = head.split(b"\r\n")
    parts = lines[0].decode("latin-1").strip().split()
    try:
        status = int(parts[1]) if len(parts) >= 2 else 0
    except ValueError:
        status = 0
    headers = []
    for raw in lines[1:]:
        if not raw:
            continue
        name, _, value = raw.partition(b":")
        headers.append((name.decode("latin-1").strip(), value.decode("latin-1").strip()))
    return status, headers


def relay_response(upstream: socket.socket, client: socket.socket, timeout: float,
                   shutdown: threading.Event, method: str = "GET") -> None:
    """Relay one HTTP response, framing-aware.

    Bytes are forwarded untouched, but the relay stops as soon as the framed
    body is complete instead of parking until EOF on a keep-alive connection:
    HEAD/204/304 responses end after the header block, non-terminal 1xx
    responses (100/103/...) are forwarded and the relay continues to the next
    head (101 is terminal), a Content-Length body ends after exactly that
    many bytes, and a chunked body ends at the terminal chunk with any
    overshoot bytes truncated. Responses with no usable framing (including
    101 upgrades) fall back to relaying until EOF or a recv timeout, as
    before. ``timeout`` bounds each recv only; request header/body absolute
    deadlines live in the forwarding paths and are untouched here.
    """
    pending = b""
    header_done = False
    mode = "eof"  # one of: none, length, chunked, eof
    remaining = 0
    tracker = None
    while not shutdown.is_set():
        try:
            if not header_done:
                index = pending.find(b"\r\n\r\n")
                if index == -1:
                    if len(pending) > MAX_HEADER_BYTES:
                        return
                    try:
                        chunk = upstream.recv(RELAY_CHUNK)
                    except socket.timeout:
                        return
                    except OSError:
                        return
                    if not chunk:
                        return
                    pending += chunk
                    continue
                head = pending[:index]
                rest = pending[index + 4:]
                pending = b""
                status, headers = _parse_response_head(head)
                client.sendall(head + b"\r\n\r\n")
                if 100 <= status < 200 and status != 101:
                    pending = rest
                    continue
                header_done = True
                if method.upper() == "HEAD" or status in (204, 304):
                    return
                if body_is_chunked(headers):
                    mode = "chunked"
                    tracker = ChunkedTracker()
                elif header_value(headers, "content-length") is None:
                    mode = "eof"
                else:
                    try:
                        remaining = content_length(headers)
                    except ValueError:
                        remaining = -1
                    mode = "length" if remaining >= 0 else "eof"
                    if remaining == 0:
                        return
                chunk = rest
                if not chunk:
                    # Fall through to recv on the next loop iteration.
                    pending = b""
                    try:
                        chunk = upstream.recv(RELAY_CHUNK)
                    except socket.timeout:
                        return
                    except OSError:
                        return
                    if not chunk:
                        return
            else:
                try:
                    chunk = upstream.recv(RELAY_CHUNK)
                except socket.timeout:
                    return
                except OSError:
                    return
                if not chunk:
                    return
            if mode == "none":
                return
            if mode == "length":
                piece = chunk[:remaining]
                if piece:
                    client.sendall(piece)
                remaining -= len(piece)
                if remaining <= 0:
                    return
            elif mode == "chunked":
                base = tracker.total_fed
                try:
                    done = tracker.feed(chunk)
                except ValueError:
                    try:
                        client.sendall(chunk)
                    except OSError:
                        pass
                    return
                piece = chunk
                if done:
                    allowed = tracker.end_offset - base if tracker.end_offset is not None else len(chunk)
                    piece = chunk[:max(0, allowed)]
                if piece:
                    client.sendall(piece)
                if done:
                    return
            else:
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
    ap.add_argument(
        "--allow-private-targets",
        action="store_true",
        help="TEST ONLY: skip the resolved-IP SSRF guard (loopback/private "
             "targets become reachable); never pass this in production",
    )
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    try:
        domain_filter = DomainFilter.from_file(args.domains)
    except (OSError, ValueError) as exc:
        print("ERROR: cannot load domains: %s" % exc, file=sys.stderr)
        return 1

    logger = Logger(args.log)
    if args.allow_private_targets:
        logger.log(
            "WARNING allow-private-targets set: loopback/private/link-local "
            "targets are NOT blocked; test only, never use in production"
        )
    shutdown = threading.Event()
    watch = None
    if not args.no_watch and (args.watch_pid or args.watch_blitz):
        watch = WatchState(
            make_alive_check(args), args.watch_interval, args.startup_grace
        )

    identity_nonce = uuid.uuid4().hex
    try:
        server = ProxyServer(
            domain_filter, logger, port=args.port, timeout=args.timeout,
            allow_private_targets=args.allow_private_targets,
            identity_nonce=identity_nonce,
        )
    except OSError as exc:
        logger.log("ERROR cannot bind %s:%s: %s" % (LOOPBACK, args.port, exc))
        logger.close()
        return 1

    pidfile_path = None
    identity_path = None
    if args.log:
        state_dir = os.path.dirname(os.path.abspath(args.log))
        pidfile_path = os.path.join(state_dir, "local-proxy.pid")
        identity_path = os.path.join(state_dir, "proxy-identity.txt")
        try:
            os.makedirs(state_dir, exist_ok=True)
            with open(pidfile_path, "w", encoding="ascii") as fh:
                fh.write("%d\n" % os.getpid())
        except OSError as exc:
            logger.log("WARNING cannot write pidfile %s: %s" % (pidfile_path, exc))
            pidfile_path = None
        try:
            with open(identity_path, "w", encoding="ascii") as fh:
                fh.write("%d %s\n" % (server.port, identity_nonce))
        except OSError as exc:
            logger.log("WARNING cannot write identity file %s: %s" % (identity_path, exc))
            identity_path = None

    print("PORT %d" % server.port, flush=True)
    logger.log("LISTEN %s:%d domains=%d" % (LOOPBACK, server.port, len(domain_filter.domains)))
    try:
        server.serve(shutdown, args.max_seconds, watch)
    except KeyboardInterrupt:
        logger.log("EXIT interrupt")
    finally:
        shutdown.set()
        server.close()
        for stale_path in (pidfile_path, identity_path):
            if stale_path:
                try:
                    os.remove(stale_path)
                except OSError:
                    pass
        logger.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
