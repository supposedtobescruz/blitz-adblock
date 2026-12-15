#!/usr/bin/env python3
"""Launch Blitz with the PAC for a short window and report what happened.

Kills any running Blitz, starts a test instance with --log-net-log, waits, then
stops it again and analyses the netlog. Restarts Blitz with the PAC at the end,
so the user is left with a working, blocked app.

Output (human readable):
    ad requests seen:      17
    ad requests blocked:   17
    ad requests succeeded: 0
    blitz CDN/app requests: 572
    known tracker requests: 4
    result: PASS

A PASS requires at least MIN_AD (default 5) ad requests, all of them failed,
and at least one Blitz request. Fewer ad requests are INCONCLUSIVE, not PASS.
Known analytics/tracker hosts are counted separately and do not affect the ad
counters.

Exit codes: 0 = pass, 1 = fail, 2 = error, 3 = inconclusive.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
import urllib.parse

LOCALAPPDATA = os.environ.get("LOCALAPPDATA", "")
EXE = os.path.join(LOCALAPPDATA, "Programs", "Blitz", "Blitz.exe")
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "build"))
DOMAINS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "domains.txt"))
NETLOG = os.path.join(ROOT, "verify-netlog.json")

MIN_AD = 5

# Chromium net_error codes that mean the dead-end proxy refused the request:
# -102 ERR_CONNECTION_REFUSED, -105 ERR_NAME_NOT_RESOLVED (PAC dead proxy
# host resolution path), -130 ERR_PROXY_CONNECTION_FAILED. Only these count
# as blocked; 0 and generic aborts (e.g. -2 ERR_FAILED) must not PASS a run.
BLOCKED_NET_ERRORS = frozenset({-102, -105, -130})

TRACKER_SUFFIXES = (
    "google-analytics.com",
    "googletagmanager.com",
    "connect.facebook.net",
    "bat.bing.com",
    "analytics.tiktok.com",
)

BLITZ_SUFFIXES = (
    "blitz.gg",
    "blitzapp.gg",
    "iesdev.com",
)

PASS = "PASS"
FAIL = "FAIL"
INCONCLUSIVE = "INCONCLUSIVE"

_DOMAINS_CACHE = None


def _remove_netlog(path: str | None = None) -> None:
    """Best-effort delete of the netlog; a missing file is fine."""
    target = NETLOG if path is None else path
    try:
        os.remove(target)
    except OSError:
        pass


def _cleanup_netlog(keep_log: bool) -> None:
    """Retention policy: the netlog is removed unless --keep-log was given."""
    if not keep_log:
        _remove_netlog()


BLITZ_IMAGE_NAMES = ("Blitz.exe", "BlitzReal.exe")


def kill_blitz(timeout: int = 15) -> None:
    # The IFEO wrapper runs the real exe as BlitzReal.exe, so both names are the
    # app; killing only one leaves a second instance behind (single-instance
    # lock and the relaunch races that follow).
    for name in BLITZ_IMAGE_NAMES:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/IM", name],
                capture_output=True,
                timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            print(
                f"WARNING: taskkill for {name} failed (continuing): {exc}",
                file=sys.stderr,
            )
    for _ in range(20):
        running = [name for name in BLITZ_IMAGE_NAMES if _image_running(name)]
        if not running:
            return
        time.sleep(0.5)


def _image_running(name: str) -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq %s" % name, "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        print(
            f"WARNING: tasklist for {name} failed (continuing): {exc}",
            file=sys.stderr,
        )
        return False
    return name.lower() in out.lower()


def load_blocked_domains() -> frozenset:
    """Load domains.txt once and cache it for the rest of the process."""
    global _DOMAINS_CACHE
    if _DOMAINS_CACHE is None:
        with open(DOMAINS, encoding="utf-8-sig") as fh:
            _DOMAINS_CACHE = frozenset(
                d.strip().lower().rstrip(".")
                for d in fh
                if d.strip() and not d.strip().startswith("#")
            )
    return _DOMAINS_CACHE


def blocked_domain(host: str, domains=None) -> bool:
    blocked = load_blocked_domains() if domains is None else domains
    parts = host.lower().rstrip(".").split(".")
    for i in range(len(parts)):
        if ".".join(parts[i:]) in blocked:
            return True
    return False


def is_tracker(host: str) -> bool:
    host = host.lower().rstrip(".")
    return any(host == suffix or host.endswith("." + suffix) for suffix in TRACKER_SUFFIXES)


def is_blitz_host(host: str) -> bool:
    """True only on a label boundary: www.blitz.gg yes, notblitz.gg no."""
    host = host.lower().rstrip(".")
    return any(host == suffix or host.endswith("." + suffix) for suffix in BLITZ_SUFFIXES)


def analyze(path: str, domains=None) -> dict:
    blocked = load_blocked_domains() if domains is None else domains
    with open(path, encoding="utf-8", errors="replace") as fh:
        data = fh.read()
    ids: dict[str, str] = {}
    for line in data.splitlines():
        if '"url":"' not in line:
            continue
        # source type 1 is URL_REQUEST; the same URL also appears under the
        # proxy resolution service (type 23), which is not a fetch
        m_id = re.search(r'"source":\{"id":(\d+),"start_time":"[^"]+","type":1\}', line)
        m_url = re.search(r'"url":"([^"]+)"', line)
        if m_id and m_url:
            ids[m_id.group(1)] = m_url.group(1)

    ad_refused = blitz = tracker = 0
    ad_failing_ids = set()
    ad_ids = {}
    for src_id, url in ids.items():
        try:
            host = urllib.parse.urlsplit(url).hostname
        except ValueError:
            continue  # malformed URL (e.g. bad IPv6 literal) must not kill analysis
        if not host:
            continue
        if is_tracker(host):
            tracker += 1
        elif blocked_domain(host, blocked):
            ad_ids[src_id] = url
        elif is_blitz_host(host):
            blitz += 1

    for line in data.splitlines():
        m = re.search(r'"source":\{"id":(\d+),"start_time":"[^"]+","type":1\}', line)
        if not m:
            continue
        src_id = m.group(1)
        e = re.search(r'"net_error":(-?\d+)', line)
        if e and src_id in ad_ids and int(e.group(1)) in BLOCKED_NET_ERRORS:
            ad_failing_ids.add(src_id)

    ad_refused = len(ad_failing_ids)
    ad_success = len(ad_ids) - len(ad_failing_ids)
    return {"ad_total": len(ad_ids), "ad_failed": len(ad_failing_ids),
            "ad_refused": ad_refused, "ad_success": ad_success, "blitz_requests": blitz,
            "tracker_success": tracker}


def classify_result(result: dict, min_ad: int = MIN_AD) -> str:
    """Pure three-state classification used by main and the tests.

    PASS needs every ad request refused by the proxy. ``ad_refused`` (the
    refusal-code count from analyze()) is authoritative when present;
    results without it fall back to ``ad_failed`` for backward compatibility.
    """
    total = int(result.get("ad_total", 0))
    refused = int(result.get("ad_refused", result.get("ad_failed", 0)))
    blitz = int(result.get("blitz_requests", 0))
    if total < min_ad:
        return INCONCLUSIVE
    if refused == total and blitz > 0:
        return PASS
    return FAIL


def launch(netlog: str | None):
    with open(os.path.join(ROOT, "blitz-pac-url.txt"), encoding="ascii") as fh:
        url = fh.read().strip()
    args = [f"--proxy-pac-url={url}", "--disable-quic"]
    if netlog:
        args.append(f"--log-net-log={netlog}")
    subprocess.Popen([EXE, *args], close_fds=True,
                      creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wait", type=int, default=60)
    ap.add_argument("--keep-log", action="store_true")
    args = ap.parse_args()

    os.makedirs(ROOT, exist_ok=True)
    try:
        if not os.path.exists(EXE):
            print(f"Blitz.exe not found: {EXE}", file=sys.stderr)
            return 2
        try:
            kill_blitz()
            try:
                subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File",
                     os.path.join(os.path.dirname(__file__), "clear_cache.ps1"), "-Force"],
                    capture_output=True, timeout=120)
            except Exception as exc:  # noqa: BLE001
                print(f"cache clear failed (continuing): {exc}")
            if os.path.exists(NETLOG):
                os.remove(NETLOG)
            launch(NETLOG)
            print(f"launched Blitz, collecting netlog for {args.wait}s...")
            time.sleep(args.wait)
        finally:
            kill_blitz()

        try:
            result = analyze(NETLOG)
        except Exception as exc:  # noqa: BLE001
            # Analysis failed but the user still needs a working, blocked Blitz.
            print(f"netlog analysis failed: {exc}", file=sys.stderr)
            try:
                launch(None)
            except Exception as launch_exc:  # noqa: BLE001
                print(f"relaunch failed: {launch_exc}", file=sys.stderr)
            return 2

        print(f"ad requests seen:      {result['ad_total']}")
        print(f"ad requests blocked:   {result['ad_failed']}")
        print(f"ad requests succeeded: {result['ad_success']}")
        print(f"blitz CDN/app requests: {result['blitz_requests']}")
        print(f"known tracker requests: {result['tracker_success']}")

        outcome = classify_result(result)
        if outcome == INCONCLUSIVE:
            print(
                "result: INCONCLUSIVE (only %d ad requests, need at least %d)"
                % (result["ad_total"], MIN_AD)
            )
        else:
            print("result:", outcome)

        # Leave a working, blocked Blitz running for the user.
        launch(None)
        return {PASS: 0, FAIL: 1, INCONCLUSIVE: 3}[outcome]
    finally:
        # The netlog holds full request URLs: delete it on every exit path
        # unless the caller explicitly asked to keep it.
        _cleanup_netlog(args.keep_log)


if __name__ == "__main__":
    sys.exit(main())
