#!/usr/bin/env python3
"""Download a snapshot of the Public Suffix List (PSL) into data/.

The list is used by make_pac.py to compute registrable domains (eTLD+1) so a
single listed host never collapses to a public suffix such as com.tr or to a
private shared suffix such as cloudfront.net.

Source: https://publicsuffix.org/list/public_suffix_list.dat
License: Mozilla Public License 2.0 (MPL-2.0).

Usage:
    python update_psl.py [-o data/public_suffix_list.dat]

The download is bounded: one timeout per attempt and at most three attempts.
Exit codes: 0 = downloaded and written, 1 = error.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import urllib.request

PSL_URL = "https://publicsuffix.org/list/public_suffix_list.dat"
MAX_ATTEMPTS = 3
TIMEOUT_SECONDS = 30
HERE = os.path.dirname(os.path.abspath(__file__))


def download(url: str, timeout: int = TIMEOUT_SECONDS) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "blitz-adblock-update-psl/1"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("-u", "--url", default=PSL_URL)
    ap.add_argument("-o", "--out", default=os.path.join(HERE, "..", "data", "public_suffix_list.dat"))
    ap.add_argument("--timeout", type=int, default=TIMEOUT_SECONDS)
    args = ap.parse_args()

    out_path = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)

    data = None
    last_error = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            data = download(args.url, timeout=args.timeout)
            break
        except Exception as exc:  # noqa: BLE001 - report and retry a bounded number of times
            last_error = exc
            print("attempt %d/%d failed: %s" % (attempt, MAX_ATTEMPTS, exc), file=sys.stderr)

    if data is None:
        print("ERROR: could not download PSL: %s" % last_error, file=sys.stderr)
        return 1

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        print("ERROR: downloaded PSL is not valid UTF-8: %s" % exc, file=sys.stderr)
        return 1
    if "BEGIN ICANN DOMAINS" not in text or "END PRIVATE DOMAINS" not in text:
        print("ERROR: downloaded content does not look like the PSL", file=sys.stderr)
        return 1
    rules = {
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("//")
    }
    if len(rules) < 5000 or "com.tr" not in rules or "cloudfront.net" not in rules:
        print(
            "ERROR: downloaded PSL failed sanity checks (%d rules, markers ok but content suspicious); keeping existing file"
            % len(rules),
            file=sys.stderr,
        )
        return 1

    fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(out_path), suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, out_path)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise

    line_count = text.count("\n") + (0 if text.endswith("\n") else 1)
    print("wrote %s (%d bytes, %d lines)" % (out_path, len(data), line_count))
    return 0


if __name__ == "__main__":
    sys.exit(main())
