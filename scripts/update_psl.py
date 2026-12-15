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
import unicodedata
import urllib.request

PSL_URL = "https://publicsuffix.org/list/public_suffix_list.dat"
MAX_ATTEMPTS = 3
TIMEOUT_SECONDS = 30
MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
DOWNLOAD_CHUNK = 65536
REQUIRED_RULES = ("co.uk", "com.tr", "cloudfront.net", "github.io")
HERE = os.path.dirname(os.path.abspath(__file__))


def download(url: str, timeout: int = TIMEOUT_SECONDS) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "blitz-adblock-update-psl/1"})
    chunks = []
    total = 0
    with urllib.request.urlopen(request, timeout=timeout) as response:
        while True:
            chunk = response.read(DOWNLOAD_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_DOWNLOAD_BYTES:
                raise ValueError(
                    "download exceeds %d bytes" % MAX_DOWNLOAD_BYTES
                )
            chunks.append(chunk)
    return b"".join(chunks)


def validate_psl_text(text: str) -> str | None:
    """Return an error string, or None when the text looks like the PSL."""
    markers = {
        "BEGIN ICANN DOMAINS": text.find("BEGIN ICANN DOMAINS"),
        "END ICANN DOMAINS": text.find("END ICANN DOMAINS"),
        "BEGIN PRIVATE DOMAINS": text.find("BEGIN PRIVATE DOMAINS"),
        "END PRIVATE DOMAINS": text.find("END PRIVATE DOMAINS"),
    }
    for name, index in markers.items():
        if index == -1:
            return "missing PSL section marker %s" % name
    if not (
        markers["BEGIN ICANN DOMAINS"]
        < markers["END ICANN DOMAINS"]
        < markers["BEGIN PRIVATE DOMAINS"]
        < markers["END PRIVATE DOMAINS"]
    ):
        return "PSL section markers out of order"
    rules = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        token = stripped.split()[0]
        body = token
        if body.startswith("!"):
            body = body[1:]
        elif body.startswith("*."):
            body = body[2:]
        if not body or "*" in body or "!" in body:
            return "invalid PSL rule syntax: %r" % token
        for label in body.split("."):
            if not label or len(label) > 63:
                return "invalid PSL rule label in %r" % token
            if not all(
                unicodedata.category(ch)[0] in "LMN" or ch in "-_" for ch in label
            ):
                return "invalid PSL rule label in %r" % token
        rules.add(token.lower())
    if len(rules) < 5000:
        return "PSL has only %d rules" % len(rules)
    for required in REQUIRED_RULES:
        if required not in rules:
            return "PSL missing required rule %s" % required
    return None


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
    validation_error = validate_psl_text(text)
    if validation_error is not None:
        print(
            "ERROR: downloaded PSL failed sanity checks (%s); keeping existing file"
            % validation_error,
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
