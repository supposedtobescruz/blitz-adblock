#!/usr/bin/env python3
"""Check GitHub Releases for a newer BlitzNoAds setup (auto-update core).

Used by launch_noads.ps1 (later integration step): at most one network
check per day (cache in build/update-check.json), network failure is a
silent exit 2 — an update check must never block or break a launch.

Exit codes: 0 = no update (or cached), 2 = check failed, 10 = update
available (single-line JSON on stdout describes the Setup asset).

Stdlib only, Python >= 3.9. No network at import time.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import uuid

API_URL = "https://api.github.com/repos/supposedtobescruz/blitz-adblock/releases/latest"
USER_AGENT = "blitz-adblock-update-check/1"
CACHE_MAX_AGE_SECONDS = 86400


def parse_version(tag):
    """'v1.2.3' -> (1, 2, 3); malformed -> None. Suffix after '-' ignored."""
    if not isinstance(tag, str):
        return None
    core = tag.strip()
    if core.startswith(("v", "V")):
        core = core[1:]
    core = core.split("-", 1)[0].split("+", 1)[0].strip()
    if not core:
        return None
    parts = core.split(".")
    out = []
    for part in parts:
        if not part.isascii() or not part.isdigit():
            return None
        out.append(int(part))
    return tuple(out)


def is_newer(latest, current):
    a = tuple(latest) if latest else ()
    b = tuple(current) if current else ()
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return a > b


def current_version(app_root):
    """version.txt wins, then pyproject.toml, else '0.0.0'."""
    vpath = os.path.join(app_root, "version.txt")
    try:
        with open(vpath, encoding="utf-8-sig") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    return line
    except OSError:
        pass
    ppath = os.path.join(app_root, "pyproject.toml")
    try:
        with open(ppath, encoding="utf-8-sig") as fh:
            text = fh.read()
    except OSError:
        return "0.0.0"
    m = re.search(r'(?m)^\s*version\s*=\s*"([^"]+)"', text)
    return m.group(1) if m else "0.0.0"


def select_setup_asset(release):
    if not isinstance(release, dict):
        return None
    assets = release.get("assets")
    if not isinstance(assets, list):
        return None
    tag = release.get("tag_name") or ""
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        if not isinstance(name, str):
            continue
        if "/" in name or "\\" in name or ".." in name.split(".")[:-1]:
            continue
        if not name.startswith("BlitzNoAds-Setup-") or not name.endswith(".exe"):
            continue
        # Bind asset to the release tag version when the name carries one.
        m = re.match(r"^BlitzNoAds-Setup-(.+?)\.exe$", name)
        if m and tag and m.group(1) != tag.lstrip("vV"):
            continue
        url = asset.get("browser_download_url") or ""
        if not isinstance(url, str):
            continue
        try:
            parsed = urllib.parse.urlparse(url)
        except ValueError:
            continue
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not (host.endswith("github.com") or host.endswith("githubusercontent.com")):
            continue
        size = asset.get("size")
        return {
            "asset_name": name,
            "asset_url": url,
            "asset_size": size if isinstance(size, int) and not isinstance(size, bool) else None,
        }
    return None


def cache_fresh(cache_path, now_ts=None, max_age=CACHE_MAX_AGE_SECONDS):
    try:
        with open(cache_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict):
        return False
    checked = data.get("checked_at")
    if isinstance(checked, bool) or not isinstance(checked, (int, float)):
        return False
    now = time.time() if now_ts is None else now_ts
    age = now - checked
    return 0 <= age < max_age


def write_cache(cache_path, data):
    parent = os.path.dirname(os.path.abspath(cache_path))
    os.makedirs(parent, exist_ok=True)
    tmp = "%s.%d.%s.tmp" % (cache_path, os.getpid(), uuid.uuid4().hex[:8])
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, cache_path)


def fetch_latest(opener=None):
    """Single GET, no retries. opener(url, timeout) -> bytes (injectable)."""
    if opener is None:
        def opener(url, timeout=8):
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
    raw = opener(API_URL, timeout=8)
    return json.loads(raw.decode("utf-8"))


def main(argv=None, fetch_fn=None):
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="Check for a newer BlitzNoAds release.")
    ap.add_argument("--app-root", default=os.path.join(here, ".."))
    ap.add_argument("--cache", default=None)
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)

    app_root = os.path.abspath(args.app_root)
    cache_path = args.cache or os.path.join(app_root, "build", "update-check.json")
    current = current_version(app_root)
    now = int(time.time())

    if not args.force and cache_fresh(cache_path, now_ts=now):
        print(json.dumps({"update": False, "cached": True, "current": current}))
        return 0

    fetch = fetch_fn or fetch_latest
    try:
        release = fetch()
    except Exception as exc:  # network/parse: silent-ish, never traceback
        print("update check failed: %s" % exc, file=sys.stderr)
        return 2

    if not isinstance(release, dict):
        print("update check failed: release payload is not an object", file=sys.stderr)
        return 2
    tag = release.get("tag_name") or ""
    if parse_version(tag) is None:
        print("update check failed: release has no parseable tag", file=sys.stderr)
        return 2
    asset = select_setup_asset(release)
    if asset is None:
        print("update check incomplete: no usable setup asset in release", file=sys.stderr)
        return 2
    cache_data = {
        "checked_at": now,
        "latest_tag": tag,
        "asset_name": asset["asset_name"] if asset else None,
        "asset_url": asset["asset_url"] if asset else None,
        "asset_size": asset["asset_size"] if asset else None,
        "current": current,
    }
    try:
        write_cache(cache_path, cache_data)
    except OSError:
        pass  # cache is best-effort

    latest_v = parse_version(tag)
    current_v = parse_version(current) or (0,)
    if asset and latest_v is not None and is_newer(latest_v, current_v):
        print(json.dumps({
            "update": True,
            "tag": tag,
            "current": current,
            "asset_name": asset["asset_name"],
            "asset_url": asset["asset_url"],
            "asset_size": asset["asset_size"],
        }))
        return 10
    print(json.dumps({"update": False, "tag": tag, "current": current}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
