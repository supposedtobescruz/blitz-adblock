#!/usr/bin/env python3
"""Keep the PAC artifacts in sync with the installed Blitz version.

Blitz updates itself in place (electron-updater rewrites
%LOCALAPPDATA%\\Programs\\Blitz\\resources\\app.asar). When the version or the
domain list changes, the PAC files and the data: URL must be rebuilt, otherwise
a stale URL keeps launching Blitz with an outdated block list.

State is kept in build/.state.json. Running this is cheap and idempotent, so the
launcher and a logon scheduled task can both call it.

Usage:
    python sync_pac.py            # regenerate only when needed
    python sync_pac.py --force    # always regenerate
    python sync_pac.py --quiet    # no stdout unless something changed

Exit codes: 0 = up to date or regenerated, 1 = error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from make_pac import (  # noqa: E402
    atomic_write_text,
    compact_pac,
    data_url,
    full_pac,
    load_domains,
)

def default_asar_path() -> str:
    """Resolve the installed app.asar from LOCALAPPDATA at call time."""
    return os.path.join(
        os.environ.get("LOCALAPPDATA", ""),
        "Programs",
        "Blitz",
        "resources",
        "app.asar",
    )


def blitz_version(asar_path: str) -> str:
    """Read package.json out of app.asar without extracting the archive."""
    with open(asar_path, "rb") as fh:
        prefix = fh.read(16)
        _, total, _, raw_len = struct.unpack("<IIII", prefix)
        raw = fh.read(raw_len)
        pad = (total - 8) - raw_len
        fh.read(pad)
        header = json.loads(raw)
        data_start = 16 + (total - 8)

        node = header.get("files", {}).get("package.json")
        if not node:
            raise ValueError("package.json missing from asar")
        fh.seek(data_start + int(node["offset"]))
        package = json.loads(fh.read(int(node["size"])).decode("utf-8"))
    return str(package.get("version", "unknown"))


def file_digest(path: str) -> str:
    # Streamed in chunks: app.asar is far too large to hold in memory whole.
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def artifacts_match(out_dir: str, expected_url: str) -> bool:
    """True when the existing PAC artifacts still hold the expected content.

    Existence alone is not enough: a truncated or empty blitz-pac-url.txt (from
    an interrupted write, a crashed editor or a disk hiccup) would otherwise be
    treated as up to date forever. The PAC bodies only need to be non-empty; the
    data: URL is the value that is actually passed to Blitz and is compared byte
    for byte against the URL computed from the current domain list.
    """
    pac_path = os.path.join(out_dir, "blitz.pac")
    mini_path = os.path.join(out_dir, "blitz-min.pac")
    url_path = os.path.join(out_dir, "blitz-pac-url.txt")
    for path in (pac_path, mini_path):
        try:
            if os.path.getsize(path) <= 0:
                return False
        except OSError:
            return False
    try:
        with open(url_path, encoding="ascii") as fh:
            actual = fh.read().strip()
    except (OSError, UnicodeDecodeError):
        return False
    return actual == expected_url.strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asar", default=None)
    ap.add_argument("--domains", default=os.path.join(HERE, "..", "domains.txt"))
    ap.add_argument("--out", default=os.path.join(HERE, "..", "build"))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    def say(message: str) -> None:
        if not args.quiet:
            print(message)

    asar = os.path.abspath(args.asar or default_asar_path())
    out_dir = os.path.abspath(args.out)
    state_path = os.path.join(out_dir, ".state.json")

    try:
        version = blitz_version(asar)
    except FileNotFoundError:
        print("ERROR: Blitz app.asar not found: %s" % asar, file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - report and let caller continue
        print("ERROR: cannot read Blitz version: %s" % exc, file=sys.stderr)
        return 1

    try:
        domains = load_domains(os.path.abspath(args.domains))
    except (OSError, ValueError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1
    if not domains:
        print("ERROR: domain list empty", file=sys.stderr)
        return 1
    digest = hashlib.sha256("\n".join(domains).encode()).hexdigest()

    state = {}
    if os.path.exists(state_path):
        try:
            with open(state_path, encoding="utf-8") as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            state = {}
        if not isinstance(state, dict):
            state = {}

    artifacts = ["blitz.pac", "blitz-min.pac", "blitz-pac-url.txt"]
    missing = [a for a in artifacts if not os.path.exists(os.path.join(out_dir, a))]

    pac = full_pac(domains)
    mini = compact_pac(domains)
    url = data_url(mini)

    if (
        not args.force
        and not missing
        and state.get("version") == version
        and state.get("domains") == digest
        and artifacts_match(out_dir, url)
    ):
        say("up to date: Blitz %s, %d domains" % (version, len(domains)))
        return 0

    os.makedirs(out_dir, exist_ok=True)

    previous_version = state.get("version")
    previous_digest = state.get("domains")
    for name, text in zip(artifacts, (pac, mini, url)):
        atomic_write_text(os.path.join(out_dir, name), text, "ascii")

    # Ask the launcher to clear the HTTP caches only when something the cached
    # creatives depend on changed. Missing or corrupt state (first ever regen)
    # counts as a first run: a clean cache then is safe and costs one backup
    # move. --force with unchanged version and digest regenerates the PAC but
    # writes no marker, because no input changed.
    # The marker is written BEFORE the new state: if it cannot be written we
    # abort without recording the new state, so the next run regenerates and
    # retries the marker instead of losing the cache clear forever.
    first_run = previous_version is None and previous_digest is None
    reasons = []
    if first_run:
        reasons.append("first run")
    else:
        if previous_version != version:
            reasons.append("version %s -> %s" % (previous_version, version))
        if previous_digest != digest:
            reasons.append("domains changed")

    if reasons:
        marker = os.path.join(out_dir, ".cache-clear")
        try:
            atomic_write_text(marker, "; ".join(reasons), "utf-8")
            print("note: %s, cache-clear marker written" % "; ".join(reasons))
        except OSError as exc:
            print("ERROR: could not write %s: %s" % (marker, exc), file=sys.stderr)
            return 1

    atomic_write_text(
        state_path,
        json.dumps(
            {
                "version": version,
                "domains": digest,
                "domain_count": len(domains),
                "asar": file_digest(asar),
                "generated": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
            },
            indent=2,
        ),
        "utf-8",
    )

    print(
        "regenerated: Blitz %s, %d domains, url %d chars"
        % (version, len(domains), len(url))
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
