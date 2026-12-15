#!/usr/bin/env python3
"""Generate proxy auto-config (PAC) files from a domain list.

Outputs:
  build/blitz.pac          full PAC, one array entry per domain
  build/blitz-min.pac      compact regex PAC
  build/blitz-pac-url.txt  data: URL wrapping blitz-min.pac (for --proxy-pac-url)

Usage:
    python make_pac.py [-d ../domains.txt] [-o build]

Domain collapsing uses the Public Suffix List (PSL) snapshot in
data/public_suffix_list.dat (source: https://publicsuffix.org/list/public_suffix_list.dat,
license: MPL-2.0). Each listed host is reduced to its registrable domain
(eTLD+1), so public suffixes such as com.tr and private shared suffixes such as
cloudfront.net never become block bases. Refresh the snapshot with
scripts/update_psl.py.

Note: Chromium in the Blitz build ignores file:// PAC URLs (the fetcher is
blocked by the network sandbox) but accepts data: URLs. That is why the compact
PAC is percent-encoded into a data: URL.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import re
import sys
import urllib.parse
import uuid

BLOCK_PROXY = "PROXY 127.0.0.1:10009"
HERE = os.path.dirname(os.path.abspath(__file__))
PSL_PATH = os.path.join(HERE, "..", "data", "public_suffix_list.dat")

_SUFFIXES = None  # cached (exact, wildcard, exception) rule sets


def _idna_encode_host(host: str) -> str:
    """IDNA-encode each label; on error keep the original label lowercased."""
    encoded = []
    for label in host.split("."):
        try:
            encoded.append(label.encode("idna").decode("ascii"))
        except (UnicodeError, ValueError):
            encoded.append(label.lower())
    return ".".join(encoded)


def load_suffixes(path: str | None = None):
    """Parse PSL rules into (exact, wildcard, exception) frozensets.

    Wildcard rules are stored without the leading ``*.`` and exception rules
    without the leading ``!``. Results are cached for the default path.
    """
    global _SUFFIXES
    if path is None and _SUFFIXES is not None:
        return _SUFFIXES

    target = path or PSL_PATH
    exact, wildcard, exception = set(), set(), set()
    with open(target, encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("//"):
                continue
            rule = line.split()[0].lower()
            if rule.startswith("!"):
                exception.add(_idna_encode_host(rule[1:]))
            elif rule.startswith("*."):
                wildcard.add(_idna_encode_host(rule[2:]))
            else:
                exact.add(_idna_encode_host(rule))

    result = (frozenset(exact), frozenset(wildcard), frozenset(exception))
    if path is None:
        _SUFFIXES = result
    return result


def _normalize_host(host: str) -> str:
    host = host.strip().lower()
    if host.endswith("."):
        host = host[:-1]
    return host


def _validate_host(host: str) -> None:
    if not host:
        raise ValueError("empty hostname")
    if len(host) > 253:
        raise ValueError("hostname too long: %s" % host)
    for label in host.split("."):
        if not label:
            raise ValueError("empty label in hostname: %s" % host)
        if len(label) > 63:
            raise ValueError("label too long in hostname: %s" % host)
        if not re.fullmatch(r"[a-z0-9_-]+", label):
            raise ValueError("invalid character in hostname: %s" % host)


def _is_ip_literal(host: str) -> bool:
    """True for IPv4/IPv6 literals (optionally bracketed)."""
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def _public_suffix_length(labels: list[str], suffixes) -> int:
    """Return how many trailing labels form the public suffix.

    The prevailing rule is the longest match among exact, wildcard and
    exception rules; ties go to the exception rule. When the prevailing rule is
    an exception, its leftmost label is removed (PSL algorithm step 5).
    """
    exact, wildcard, exception = suffixes
    count = len(labels)
    best_len = 0
    best_is_exception = False
    for i in range(count):
        candidate = ".".join(labels[i:])
        length = count - i
        if candidate in exception:
            if length > best_len or (length == best_len and not best_is_exception):
                best_len = length
                best_is_exception = True
        if candidate in exact:
            if length > best_len or (length == best_len and not best_is_exception):
                best_len = length
                best_is_exception = False
    # A wildcard rule ``*.x`` matches one extra label, so it spans labels(x)+1.
    for i in range(count - 1):
        if ".".join(labels[i + 1:]) in wildcard:
            length = count - i
            if length > best_len or (length == best_len and not best_is_exception):
                best_len = length
                best_is_exception = False
    if best_len == 0:
        return 1  # implicit "*" default rule
    if best_is_exception:
        return best_len - 1
    return best_len


def is_public_suffix(host: str, suffixes=None) -> bool:
    """True when host is itself a public suffix (ICANN or PRIVATE section)."""
    host = _normalize_host(host)
    _validate_host(host)
    labels = host.split(".")
    rules = load_suffixes() if suffixes is None else suffixes
    return len(labels) <= _public_suffix_length(labels, rules)


def registrable_domain(host: str, suffixes=None) -> str:
    """Return the registrable domain (eTLD+1) for host.

    If host is itself a public suffix, or shorter than eTLD+1, it is returned
    unchanged. For example:
        example.co.uk            -> example.co.uk
        a.example.co.uk          -> example.co.uk
        com.tr                   -> com.tr
        dn0qt3r0xannq.cloudfront.net -> dn0qt3r0xannq.cloudfront.net
    """
    host = _normalize_host(host)
    if _is_ip_literal(host):
        return host
    _validate_host(host)
    labels = host.split(".")
    rules = load_suffixes() if suffixes is None else suffixes
    suffix_len = _public_suffix_length(labels, rules)
    if len(labels) <= suffix_len:
        return host
    return ".".join(labels[-(suffix_len + 1):])


def load_domains(path: str) -> list[str]:
    with open(path, encoding="utf-8-sig") as fh:
        suffixes = load_suffixes()
        seen = set()
        domains = []
        for line in fh:
            raw = line.strip()
            if not raw or raw.startswith("#"):
                continue
            domain = _normalize_host(raw)
            if _is_ip_literal(domain):
                raise ValueError("IP literal in domain list: %s" % domain)
            _validate_host(domain)
            if is_public_suffix(domain, suffixes):
                raise ValueError("public suffix in domain list: %s" % domain)
            if domain not in seen:
                seen.add(domain)
                domains.append(domain)
    return domains


def base_domains(domains: list[str]) -> list[str]:
    """Collapse hostnames to registrable domains so one regex covers subdomains."""
    suffixes = load_suffixes()
    return sorted({registrable_domain(host, suffixes) for host in domains})


def full_pac(domains: list[str]) -> str:
    arr = ",\n  ".join('"%s"' % d for d in domains)
    return (
        "// Blitz ad block - only effective when passed via --proxy-pac-url\n"
        "var BLOCKED = [\n  %s\n];\n"
        "function FindProxyForURL(url, host) {\n"
        "  host = host.toLowerCase().replace(/\\.$/, \"\");\n"
        "  for (var i = 0; i < BLOCKED.length; i++) {\n"
        "    var d = BLOCKED[i];\n"
        "    if (host === d || host.slice(-(d.length + 1)) === \".\" + d) {\n"
        '      return "%s";\n'
        "    }\n"
        "  }\n"
        '  return "DIRECT";\n'
        "}\n" % (arr, BLOCK_PROXY)
    )


def compact_pac(domains: list[str]) -> str:
    alt = "|".join(re.escape(b) for b in base_domains(domains))
    return (
        "function FindProxyForURL(u,h){h=h.toLowerCase().replace(/\\.$/,\"\");"
        "return/(^|\\.)(%s)$/.test(h)?\"%s\":\"DIRECT\"}" % (alt, BLOCK_PROXY)
    )


def data_url(pac: str) -> str:
    return "data:application/x-ns-proxy-autoconfig," + urllib.parse.quote(
        pac, safe="-._~!$&'()*+,;=:@/?"
    )


def atomic_write_text(path: str, text: str, encoding: str = "ascii") -> None:
    """Write text via a unique temp file next to its target, then os.replace.

    A launch racing this write sees either the old complete file or the new
    complete file, never a half-written PAC or data: URL. The temp name includes
    the pid and a random token so two concurrent generators cannot collide, and
    it is removed again when the write or the replace fails.
    """
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    temp = os.path.join(
        directory,
        ".%s.%d.%s.tmp" % (os.path.basename(path), os.getpid(), uuid.uuid4().hex),
    )
    try:
        with open(temp, "w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("-d", "--domains", default=os.path.join(here, "..", "domains.txt"))
    ap.add_argument("-o", "--out", default=os.path.join(here, "..", "build"))
    args = ap.parse_args()

    try:
        domains = load_domains(args.domains)
    except (OSError, ValueError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1
    if not domains:
        print("no domains in %s" % args.domains)
        return 1

    os.makedirs(args.out, exist_ok=True)
    pac = full_pac(domains)
    mini = compact_pac(domains)
    url = data_url(mini)

    targets = {
        "blitz.pac": pac,
        "blitz-min.pac": mini,
        "blitz-pac-url.txt": url,
    }
    for name, text in targets.items():
        atomic_write_text(os.path.join(args.out, name), text, "ascii")
        print("%-18s %6d bytes" % (name, len(text)))

    print("domains=%d bases=%d" % (len(domains), len(base_domains(domains))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
