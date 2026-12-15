#!/usr/bin/env python3
"""Discover ad domains from observed Blitz traffic and flag stale list entries.

Reads (all read-only):
  * the Chromium cookie database at ``%APPDATA%\\Blitz\\Network\\Cookies``
    (snapshotted with the SQLite online backup API so WAL pages are included
    and a running Blitz is never touched),
  * an optional netlog (``build/verify-netlog.json`` by default),
  * the current ``domains.txt`` via ``make_pac.load_domains``,
  * optional EasyList / EasyPrivacy files for an upstream corroboration flag.

The script never edits ``domains.txt``. ``--emit-domain-lines`` prints candidate
lines a human can paste into it after review.

Offline upstream lists (download once, no network access at scan time):

    curl.exe -L -o build/easylist.txt https://easylist.to/easylist/easylist.txt
    curl.exe -L -o build/easyprivacy.txt https://easylist.to/easylist/easyprivacy.txt
    python scripts/discover_domains.py --easylist build/easylist.txt \
        --easyprivacy build/easyprivacy.txt

Exit codes: 0 = scan completed (findings are informational), 2 = source error.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

import make_pac  # noqa: E402

DEFAULT_NETLOG = os.path.join(ROOT, "build", "verify-netlog.json")
DEFAULT_DOMAINS = os.path.join(ROOT, "domains.txt")


def _env_path(env_name: str, *parts: str) -> str:
    """Build a path from an env var resolved at call time.

    A missing env var yields an absolute sentinel path that does not exist, so
    callers report "not found" instead of silently reading a cwd-relative path.
    """
    base = os.environ.get(env_name)
    if not base:
        base = os.path.join(os.path.abspath(os.sep), "%s-unset" % env_name)
    return os.path.join(base, *parts)


def default_cookies_path() -> str:
    return _env_path("APPDATA", "Blitz", "Network", "Cookies")


# Blitz data partners and infrastructure. Never propose these as ad domains.
BUILTIN_ALLOWLIST = (
    "blitz.gg",
    "blitzapp.gg",
    "iesdev.com",
    "championselect.net",
    "microsoft.com",
    "googleapis.com",
    "gstatic.com",
    "windows.net",
    "azureedge.net",
)

COPY_ATTEMPTS = 2
COPY_RETRY_DELAY = 0.5

# Prefix for the throwaway cookie-snapshot directory. Stale copies from a
# crashed run are swept on the next start.
TEMP_PREFIX = "blitz-cookies-"
STALE_TEMP_SECONDS = 24 * 60 * 60
SWEEP_LIMIT = 100

_NETLOG_URL_RE = re.compile(r'"url":"([^"]+)"')
_NETLOG_SOURCE_RE = re.compile(
    r'"source":\{"id":(\d+),"start_time":"[^"]+","type":1\}'
)
_UPSTREAM_RE = re.compile(r"^\|\|([a-z0-9._-]+)\^")


class DiscoveryError(Exception):
    """A required input could not be read; main() exits with status 2."""


def sweep_stale_temp_dirs(
    base_dir: str | None = None,
    prefix: str = TEMP_PREFIX,
    max_age_seconds: int = STALE_TEMP_SECONDS,
    limit: int = SWEEP_LIMIT,
    now: float | None = None,
) -> int:
    """Delete stale snapshot dirs left behind by an earlier crashed run.

    Only directories directly under ``base_dir`` (default: the system temp
    dir) whose name starts with ``prefix`` and whose mtime is older than
    ``max_age_seconds`` are removed. The scan is bounded to ``limit`` entries
    and every error is ignored: cleanup must never break discovery.
    """
    base = tempfile.gettempdir() if base_dir is None else base_dir
    current = time.time() if now is None else now
    try:
        with os.scandir(base) as it:
            entries = list(it)
    except OSError:
        return 0

    removed = 0
    for entry in entries[:limit]:
        try:
            if not entry.name.startswith(prefix):
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            if current - entry.stat(follow_symlinks=False).st_mtime < max_age_seconds:
                continue
            shutil.rmtree(entry.path, ignore_errors=True)
            if not os.path.exists(entry.path):
                removed += 1
        except OSError:
            continue
    return removed


def normalize_host(host: str) -> str:
    host = host.strip().lower()
    if host.startswith("."):
        host = host[1:]
    if host.endswith("."):
        host = host[:-1]
    return host


def _usable_host(host: str) -> bool:
    if not host or "." not in host or len(host) > 253:
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    return all(label and len(label) <= 63 for label in host.split("."))


def _suffix_match(host: str, entries) -> bool:
    """True when host equals an entry or is a subdomain of one."""
    host = normalize_host(host)
    labels = host.split(".")
    for i in range(len(labels)):
        if ".".join(labels[i:]) in entries:
            return True
    return False


def copy_cookies_db(src: str, dst: str, attempts: int = COPY_ATTEMPTS) -> None:
    """Snapshot the cookie DB with the SQLite online backup API.

    A plain file copy misses pages still in the ``-wal`` sidecar while Blitz is
    running; the backup API reads a consistent snapshot through a read-only
    source connection instead. Bounded retry because Blitz may briefly lock it.
    """
    if not os.path.exists(src):
        raise DiscoveryError(
            "cookies database not found: %s (is Blitz installed?)" % src
        )
    uri = Path(src).resolve().as_uri() + "?mode=ro"
    last_error = None
    for attempt in range(attempts):
        src_con = None
        dst_con = None
        try:
            src_con = sqlite3.connect(uri, uri=True, timeout=5)
            dst_con = sqlite3.connect(dst)
            src_con.backup(dst_con)
            dst_con.commit()
            return
        except sqlite3.Error as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(COPY_RETRY_DELAY)
        finally:
            for con in (dst_con, src_con):
                if con is not None:
                    try:
                        con.close()
                    except sqlite3.Error:
                        pass
    try:
        os.remove(dst)
    except OSError:
        pass
    raise DiscoveryError(
        "could not copy cookies database %s after %d attempts: %s"
        % (src, attempts, last_error)
    )


def collect_cookie_hosts(db_path: str) -> dict:
    """Return {host_key: cookie_count} from a cookie DB copy (read-only)."""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    con = None
    try:
        con = sqlite3.connect(uri, uri=True)
        rows = con.execute(
            "select host_key, count(*) from cookies group by host_key"
        ).fetchall()
    except sqlite3.Error as exc:
        raise DiscoveryError("cannot read cookies database %s: %s" % (db_path, exc))
    finally:
        if con is not None:
            con.close()

    counts: dict[str, int] = {}
    for host_key, count in rows:
        host = normalize_host(host_key or "")
        if _usable_host(host):
            counts[host] = counts.get(host, 0) + int(count)
    return counts


def collect_netlog_hosts(path: str) -> dict:
    """Return {host: request_count} from a netlog, streaming line by line."""
    requests: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"url":"' not in line:
                    continue
                source = _NETLOG_SOURCE_RE.search(line)
                url = _NETLOG_URL_RE.search(line)
                if source and url:
                    requests[source.group(1)] = url.group(1)
    except OSError as exc:
        raise DiscoveryError("cannot read netlog %s: %s" % (path, exc))

    counts: dict[str, int] = {}
    for url in requests.values():
        try:
            host = urlsplit(url).hostname
        except ValueError:
            continue
        host = normalize_host(host or "")
        if _usable_host(host):
            counts[host] = counts.get(host, 0) + 1
    return counts


def parse_upstream_hosts(path: str) -> set:
    """Parse only ``||host^`` anchored rules from an EasyList-style file."""
    hosts = set()
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                match = _UPSTREAM_RE.match(line.strip().lower())
                if match:
                    host = match.group(1)
                    if _usable_host(host):
                        hosts.add(host)
    except OSError as exc:
        raise DiscoveryError("cannot read upstream list %s: %s" % (path, exc))
    return hosts


def load_allowlist(path: str | None = None) -> set:
    """Built-in allowlist plus optional extra file, suffix-matched."""
    entries = {normalize_host(host) for host in BUILTIN_ALLOWLIST}
    if path:
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    raw = line.strip()
                    if not raw or raw.startswith("#"):
                        continue
                    host = normalize_host(raw)
                    if host:
                        entries.add(host)
        except OSError as exc:
            raise DiscoveryError("cannot read allowlist %s: %s" % (path, exc))
    return entries


def load_domain_set(path: str) -> list:
    try:
        return make_pac.load_domains(path)
    except (OSError, ValueError) as exc:
        raise DiscoveryError("cannot read domain list %s: %s" % (path, exc))


def _observed_suffixes(hosts) -> set:
    suffixes = set()
    for host in hosts:
        labels = host.split(".")
        for i in range(len(labels)):
            suffixes.add(".".join(labels[i:]))
    return suffixes


def classify(
    cookie_counts: dict,
    netlog_counts: dict,
    domains,
    allowlist,
    upstream,
    suffixes=None,
) -> dict:
    """Pure classification used by main and the tests.

    Returns ``{"candidates": [...], "prune_review": [...], "summary": {...}}``.
    Candidate rows are grouped by registrable domain but keep concrete hosts.
    """
    suffixes = make_pac.load_suffixes() if suffixes is None else suffixes
    domain_set = set(domains)

    hosts: dict[str, dict] = {}
    for source, counts in (("cookies", cookie_counts), ("netlog", netlog_counts)):
        for raw_host, count in counts.items():
            host = normalize_host(raw_host)
            if not _usable_host(host):
                continue
            row = hosts.setdefault(host, {"cookies": 0, "netlog": 0})
            row[source] += int(count)

    groups: dict[str, dict] = {}
    for host, counts in hosts.items():
        if _suffix_match(host, domain_set):
            continue
        if _suffix_match(host, allowlist):
            continue
        try:
            if make_pac.is_public_suffix(host, suffixes):
                continue
        except ValueError:
            continue
        try:
            base = make_pac.registrable_domain(host, suffixes)
        except ValueError:
            continue
        group = groups.setdefault(
            base,
            {"domain": base, "hosts": [], "cookies": 0, "netlog": 0},
        )
        group["hosts"].append(host)
        group["cookies"] += counts["cookies"]
        group["netlog"] += counts["netlog"]

    candidates = []
    for group in groups.values():
        group["hosts"].sort()
        group["upstream"] = any(
            _suffix_match(host, upstream) for host in group["hosts"]
        )
        total = group["cookies"] + group["netlog"]
        if group["upstream"]:
            group["suggestion"] = "ADD-CANDIDATE"
        elif total >= 2:
            group["suggestion"] = "REVIEW"
        else:
            group["suggestion"] = "WEAK-REVIEW"
        candidates.append(group)
    candidates.sort(key=lambda row: (-row["cookies"], -row["netlog"], row["domain"]))

    observed = _observed_suffixes(hosts)
    prune_review = []
    covered = 0
    for domain in domains:
        if domain in observed:
            covered += 1
            continue
        try:
            base = make_pac.registrable_domain(domain, suffixes)
        except ValueError:
            base = domain
        if base in observed:
            covered += 1
            continue
        prune_review.append(
            {"domain": domain, "note": "review only, absence != dead"}
        )
    prune_review.sort(key=lambda row: row["domain"])

    summary = {
        "cookie_hosts": len(cookie_counts),
        "netlog_hosts": len(netlog_counts),
        "observed_hosts": len(hosts),
        "listed_domains": len(domains),
        "covered_domains": covered,
        "candidates": len(candidates),
        "prune_review": len(prune_review),
        "upstream_loaded": bool(upstream),
        "allowlist_entries": len(allowlist),
    }
    return {
        "candidates": candidates,
        "prune_review": prune_review,
        "summary": summary,
    }


def render_table(result: dict, upstream_loaded: bool) -> str:
    summary = result["summary"]
    lines = []
    lines.append("CANDIDATES (grouped by registrable domain)")
    if result["candidates"]:
        lines.append(
            "%-34s %5s %5s %8s  %-13s %s"
            % ("domain", "cook", "net", "upstream", "suggestion", "hosts")
        )
        for row in result["candidates"]:
            lines.append(
                "%-34s %5d %5d %8s  %-13s %s"
                % (
                    row["domain"],
                    row["cookies"],
                    row["netlog"],
                    "yes" if row["upstream"] else "no",
                    row["suggestion"],
                    ", ".join(row["hosts"]),
                )
            )
    else:
        lines.append("(none)")
    if not upstream_loaded:
        lines.append("note: upstream lists not provided; upstream flags are all 'no'")

    lines.append("")
    lines.append("PRUNE-REVIEW (review only, absence != dead)")
    if result["prune_review"]:
        for row in result["prune_review"]:
            lines.append("%-40s %s" % (row["domain"], row["note"]))
    else:
        lines.append("(none)")

    lines.append("")
    lines.append(
        "summary: observed=%d (cookies=%d netlog=%d) listed=%d covered=%d "
        "candidates=%d prune_review=%d"
        % (
            summary["observed_hosts"],
            summary["cookie_hosts"],
            summary["netlog_hosts"],
            summary["listed_domains"],
            summary["covered_domains"],
            summary["candidates"],
            summary["prune_review"],
        )
    )
    return "\n".join(lines)


def render_markdown(result: dict) -> str:
    summary = result["summary"]
    lines = [
        "# Domain discovery report",
        "",
        "Observed hosts: %d (cookies %d, netlog %d). Listed domains: %d, "
        "covered: %d."
        % (
            summary["observed_hosts"],
            summary["cookie_hosts"],
            summary["netlog_hosts"],
            summary["listed_domains"],
            summary["covered_domains"],
        ),
        "",
    ]
    tiers = ("ADD-CANDIDATE", "REVIEW", "WEAK-REVIEW")
    for tier in tiers:
        rows = [row for row in result["candidates"] if row["suggestion"] == tier]
        lines += [
            "## %s" % tier,
            "",
            "| domain | hosts | cookies | netlog | upstream | suggestion |",
            "|---|---|---|---|---|---|",
        ]
        for row in rows:
            lines.append(
                "| %s | %s | %d | %d | %s | %s |"
                % (
                    row["domain"],
                    ", ".join(row["hosts"]),
                    row["cookies"],
                    row["netlog"],
                    "yes" if row["upstream"] else "no",
                    row["suggestion"],
                )
            )
        if not rows:
            lines.append("| _none_ | | | | | |")
        lines.append("")
    lines += [
        "## PRUNE-REVIEW",
        "",
        "Review only: absence from this snapshot is not proof a domain is dead.",
        "",
        "| domain | note |",
        "|---|---|",
    ]
    for row in result["prune_review"]:
        lines.append("| %s | %s |" % (row["domain"], row["note"]))
    if not result["prune_review"]:
        lines.append("| _none_ | |")
    lines.append("")
    return "\n".join(lines)


def domain_lines(result: dict) -> list:
    return [
        "%s  # cookies:%d upstream:%s"
        % (row["domain"], row["cookies"], "yes" if row["upstream"] else "no")
        for row in result["candidates"]
    ]


def _resolved_path(path) -> str:
    return os.path.realpath(os.path.abspath(path))


def _out_aliases_input(out_path, input_paths) -> bool:
    """True when --out resolves to the same file as any read input."""
    if not out_path:
        return False
    resolved_out = _resolved_path(out_path)
    for candidate in input_paths:
        if candidate and _resolved_path(candidate) == resolved_out:
            return True
    return False


def _resolve_upstream(args) -> tuple:
    upstream = set()
    loaded = False
    for path in (args.easylist, args.easyprivacy):
        if path:
            upstream |= parse_upstream_hosts(path)
            loaded = True
    return upstream, loaded


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="Discover ad domains from Blitz cookies/netlog; never edits domains.txt."
    )
    ap.add_argument("--cookies", default=None, help="cookie DB path (default: %%APPDATA%%\\Blitz\\Network\\Cookies)")
    ap.add_argument(
        "--netlog", default=None, help="netlog path (default: build/verify-netlog.json)"
    )
    ap.add_argument("--domains", default=DEFAULT_DOMAINS, help="current domain list")
    ap.add_argument("--allowlist", default=None, help="extra allowlist file")
    ap.add_argument("--easylist", default=None, help="EasyList file (offline)")
    ap.add_argument("--easyprivacy", default=None, help="EasyPrivacy file (offline)")
    ap.add_argument("--out", default=None, help="write markdown (or .json) report")
    ap.add_argument("--json", action="store_true", help="print JSON to stdout")
    ap.add_argument(
        "--emit-domain-lines",
        action="store_true",
        help="print paste-ready domains.txt lines (never edits the file)",
    )
    args = ap.parse_args(argv)

    input_paths = [args.domains, args.cookies, args.netlog, args.allowlist]
    if args.cookies is None:
        input_paths.append(default_cookies_path())
    if args.netlog is None and os.path.exists(DEFAULT_NETLOG):
        input_paths.append(DEFAULT_NETLOG)
    if _out_aliases_input(args.out, input_paths):
        print(
            "ERROR: --out resolves to an input file and would overwrite it: %s" % args.out,
            file=sys.stderr,
        )
        return 2

    # A crashed run may have left its cookie snapshot behind; drop stale ones.
    sweep_stale_temp_dirs()

    try:
        cookies_path = args.cookies or default_cookies_path()
        domains = load_domain_set(args.domains)
        allowlist = load_allowlist(args.allowlist)
        upstream, upstream_loaded = _resolve_upstream(args)

        with tempfile.TemporaryDirectory(prefix=TEMP_PREFIX) as tmp:
            db_copy = os.path.join(tmp, "Cookies")
            copy_cookies_db(cookies_path, db_copy)
            cookie_counts = collect_cookie_hosts(db_copy)

        netlog_path = args.netlog
        if netlog_path is None and os.path.exists(DEFAULT_NETLOG):
            netlog_path = DEFAULT_NETLOG
        if netlog_path and not os.path.exists(netlog_path):
            raise DiscoveryError("netlog not found: %s" % netlog_path)
        netlog_counts = collect_netlog_hosts(netlog_path) if netlog_path else {}

        result = classify(cookie_counts, netlog_counts, domains, allowlist, upstream)
    except DiscoveryError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(render_table(result, upstream_loaded))
        if args.emit_domain_lines:
            print("")
            print("domains.txt lines (review before pasting):")
            for line in domain_lines(result):
                print(line)

    if args.out:
        try:
            with open(args.out, "w", encoding="utf-8") as fh:
                if args.out.lower().endswith(".json"):
                    fh.write(json.dumps(result, indent=2, sort_keys=True))
                else:
                    fh.write(render_markdown(result))
        except OSError as exc:
            print("ERROR: cannot write %s: %s" % (args.out, exc), file=sys.stderr)
            return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
