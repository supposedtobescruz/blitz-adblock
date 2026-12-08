#!/usr/bin/env python3
"""Watch a Blitz launch for a self-update and restart it with a fresh PAC.

Started (hidden) by launch_noads.ps1 right after Blitz is launched. It tails the
Blitz app log for the updater verdict:

  * "Update ... is not available"  -> no update, exit immediately (typically
     within a few seconds of the launch).
  * "Found version ..." / download -> update in progress, keep watching.

While an update is pending it polls the installed app.asar version. When the
version changes it rebuilds the PAC (sync_pac.py), stops any Blitz process that
was relaunched without our `--proxy-pac-url`, and starts Blitz again with the new
PAC. Only one restart is ever performed.

If no update is pending the process exits and nothing is left running, unless
`--session` was passed: then it keeps polling the version in the background for
the rest of the session (Blitz checks for updates hourly). A mid-session update
relaunches Blitz without the PAC. Session mode only restarts a *young* process
(the updater just relaunched it, so the user is still at login); an older
process is left alone and the next launcher click fixes it. The session loop is
hard-capped by `--session-max-seconds` (default 8 hours).

Usage (normally called by the launcher):
    python watch_update.py --since-bytes 123456 --session
    python watch_update.py --since-bytes 123456 --log-boot-seconds 120
    python watch_update.py --disable            # no-op
Exit codes: 0 = nothing to do / handled, 1 = error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

from logutil import rotate_log  # noqa: E402

ASAR = os.path.join(
    os.environ.get("LOCALAPPDATA", ""), "Programs", "Blitz", "resources", "app.asar"
)
EXE = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Blitz", "Blitz.exe")
APP_LOG = os.path.join(os.environ.get("APPDATA", ""), "Blitz", "app.log")
PAC_URL = os.path.join(ROOT, "build", "blitz-pac-url.txt")
STATE = os.path.join(ROOT, "build", ".state.json")
WATCH_LOG = os.path.join(ROOT, "build", "update-watch.log")

NO_UPDATE = ("is not available", "not available (latest version", "checking for update failed")
UPDATE_FOUND = ("found version", "downloading update", "update downloaded", "update available", "new version")

# One CIM query, same output shape as diagnose.PS_QUERY so the parser is shared.
PS_MAIN_PROCESS = r"""
$p = Get-CimInstance Win32_Process -Filter "Name='Blitz.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -notmatch '--type=' } |
    Sort-Object CreationDate |
    Select-Object -First 1
if (-not $p) { Write-Output 'NONE'; exit 0 }
Write-Output ('PID: ' + $p.ProcessId)
Write-Output ('CREATED: ' + $p.CreationDate.ToString('yyyy-MM-dd HH:mm:ss'))
Write-Output ('PAC: ' + [bool]($p.CommandLine -match '--proxy-pac-url'))
"""


def log(message: str) -> None:
    rotate_log(WATCH_LOG)
    try:
        os.makedirs(os.path.dirname(WATCH_LOG), exist_ok=True)
        with open(WATCH_LOG, "a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), message))
    except OSError:
        pass


def read_since(path: str, offset: int) -> tuple[list[str], int]:
    """Return appended lines and the new offset. Handles log rotation."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return [], offset
    if size < offset:
        offset = 0
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        fh.seek(offset)
        chunk = fh.read()
        offset = fh.tell()
    return chunk.splitlines(), offset


def classify(lines: list[str]) -> str | None:
    for line in lines:
        low = line.lower()
        if any(marker in low for marker in UPDATE_FOUND):
            return "update"
        if any(marker in low for marker in NO_UPDATE):
            return "none"
    return None


def installed_version(asar_path: str = ASAR) -> str | None:
    try:
        from sync_pac import blitz_version

        return blitz_version(asar_path)
    except Exception:  # noqa: BLE001 - version detection is best effort
        return None


def blitz_pids() -> list[int]:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq Blitz.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=20,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    pids = []
    for line in out.splitlines():
        match = re.match(r'"Blitz\.exe","(\d+)"', line.strip(), re.IGNORECASE)
        if match:
            pids.append(int(match.group(1)))
    return pids


def stop_blitz() -> None:
    log("stopping Blitz processes before restart")
    subprocess.run(["taskkill", "/F", "/T", "/IM", "Blitz.exe"], capture_output=True, timeout=60)
    for _ in range(20):
        if not blitz_pids():
            return
        time.sleep(1)


def sync_pac() -> bool:
    try:
        result = subprocess.run(
            [sys.executable, os.path.join(HERE, "sync_pac.py"), "--force"],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if result.returncode != 0:
            log("sync_pac failed: %s" % (result.stderr.strip() or result.stdout.strip()))
            return False
        log("pac rebuilt: %s" % result.stdout.strip())
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        log("sync_pac error: %s" % exc)
        return False


def clear_cache() -> None:
    script = os.path.join(HERE, "clear_cache.ps1")
    if not os.path.exists(script):
        return
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if result.stdout.strip():
            log("cache: %s" % result.stdout.strip())
    except (OSError, subprocess.SubprocessError) as exc:
        log("cache clear error: %s" % exc)


def launch_with_pac() -> None:
    try:
        with open(PAC_URL, encoding="ascii") as fh:
            url = fh.read().strip()
    except OSError as exc:
        log("cannot read PAC URL: %s" % exc)
        return
    if not os.path.exists(EXE):
        log("Blitz.exe missing: %s" % EXE)
        return
    subprocess.Popen(
        [EXE, '--proxy-pac-url="%s"' % url, "--disable-quic"],
        close_fds=True,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
    )
    log("relaunched Blitz with fresh PAC")


def process_age_seconds(created: str, now: float | None = None) -> float | None:
    """Age of a process from diagnose's local-time CREATED stamp, or None."""
    if not created:
        return None
    try:
        started = time.mktime(time.strptime(created, "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return None
    return max(0.0, (time.time() if now is None else now) - started)


def main_process_info() -> dict | None:
    """Return {pid, has_pac, age_seconds} for the Blitz main process.

    One powershell CIM query with a 15 s timeout. Any failure (no process,
    powershell missing, unparsable output) returns None; this never raises so
    the session loop can fall back to the safe "defer" decision.
    """
    try:
        from diagnose import parse_main_process
    except Exception:  # noqa: BLE001 - optional sibling module
        return None

    exe = shutil.which("powershell") or "powershell"
    try:
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", PS_MAIN_PROCESS],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        info = parse_main_process(proc.stdout)
    except Exception:  # noqa: BLE001 - parsing is best effort
        return None
    if not info:
        return None
    return {
        "pid": info.get("pid"),
        "has_pac": info.get("has_pac"),
        "age_seconds": process_age_seconds(info.get("created", "")),
    }


def decide_on_version_change(
    *,
    version_changed: bool,
    has_pac: bool | None,
    process_age_seconds: float | None,
    grace_seconds: float,
) -> str:
    """Decide what to do when the installed version changed mid-session.

    Returns one of:

    * ``"none"``    - nothing to do (version unchanged, or PAC already applied)
    * ``"restart"`` - the updater just relaunched a young, PAC-less process;
                      rebuild + relaunch it now
    * ``"defer"``   - a PAC-less process is old enough to be a live session, or
                      we could not tell; leave it alone. The next launcher click
                      restarts it safely.

    Restarting an established session is never allowed: a mid-game restart is
    worse than a few hours without blocking.
    """
    if not version_changed:
        return "none"
    if has_pac is True:
        return "none"
    if has_pac is False:
        if process_age_seconds is not None and process_age_seconds < grace_seconds:
            return "restart"
        return "defer"
    return "defer"


def session_watch(
    *,
    version_fn,
    info_fn,
    pids_fn,
    sync_fn,
    clear_cache_fn,
    stop_fn,
    launch_fn,
    log_fn=log,
    sleep_fn=time.sleep,
    poll_seconds: float = 300,
    max_polls: int,
    grace_seconds: float = 600,
    started_version: str,
) -> str:
    """Poll the installed version for the rest of the session.

    Every action is injected so tests can run hermetically. At most
    ``max_polls`` iterations; the caller derives it from a hard time cap.

    Outcomes: ``"app-closed"``, ``"restarted"``, ``"deferred"``,
    ``"already-pac"``, ``"timeout"``.
    """
    for _ in range(max(0, max_polls)):
        if not pids_fn():
            log_fn("session watch: Blitz closed, stopping")
            return "app-closed"

        current = version_fn()
        if current is not None and current != started_version:
            info = info_fn() or {}
            decision = decide_on_version_change(
                version_changed=True,
                has_pac=info.get("has_pac"),
                process_age_seconds=info.get("age_seconds"),
                grace_seconds=grace_seconds,
            )
            if decision == "restart":
                log_fn(
                    "session watch: version %s -> %s, young PAC-less process; "
                    "rebuilding PAC and restarting" % (started_version, current)
                )
                sync_fn()
                clear_cache_fn()
                stop_fn()
                launch_fn()
                return "restarted"
            if decision == "defer":
                log_fn(
                    "session watch: version %s -> %s but the running process is "
                    "PAC-less and not freshly launched; deferring to the next "
                    "launcher start" % (started_version, current)
                )
                return "deferred"
            log_fn(
                "session watch: version %s -> %s, running Blitz already has the "
                "PAC; nothing to do" % (started_version, current)
            )
            return "already-pac"

        sleep_fn(poll_seconds)

    log_fn("session watch: poll cap reached, stopping")
    return "timeout"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asar", default=ASAR)
    ap.add_argument("--log", default=APP_LOG)
    ap.add_argument("--since-bytes", type=int, default=0)
    ap.add_argument("--boot-seconds", type=int, default=150)
    ap.add_argument("--update-seconds", type=int, default=1800)
    ap.add_argument("--poll", type=int, default=4)
    ap.add_argument("--restart-grace", type=int, default=120)
    ap.add_argument("--session", action="store_true")
    ap.add_argument("--session-poll", type=int, default=300)
    ap.add_argument("--session-max-seconds", type=int, default=28800)
    ap.add_argument("--session-max-polls", type=int, default=None)
    ap.add_argument("--session-grace", type=int, default=600)
    ap.add_argument("--disable", action="store_true")
    args = ap.parse_args()

    if args.disable:
        return 0

    started_version = installed_version(args.asar)
    if not started_version:
        log("cannot read installed version, exiting")
        return 0

    log("watching launch, version %s" % started_version)

    # Phase 1: wait for the updater verdict in the app log.
    offset = max(0, args.since_bytes)
    verdict = None
    deadline = time.time() + args.boot_seconds
    while time.time() < deadline:
        lines, offset = read_since(args.log, offset)
        if lines:
            verdict = classify(lines)
            if verdict:
                break
        if not blitz_pids():
            log("Blitz closed before the updater verdict, exiting")
            return 0
        time.sleep(args.poll)

    if verdict != "update":
        log("no pending update (%s), exiting" % (verdict or "no verdict"))
        if verdict == "none" and args.session:
            # Blitz checks for updates hourly. Keep watching the version for the
            # rest of the session, but only a freshly relaunched PAC-less
            # process is restarted (see decide_on_version_change). A missing
            # verdict is deliberately not handled: a broken launch should not
            # be babysat.
            max_polls = args.session_max_polls
            if max_polls is None:
                max_polls = max(
                    1, int(args.session_max_seconds / max(1, args.session_poll))
                )
            log(
                "entering session watch (poll %ds, max %d polls, young-process "
                "grace %ds)" % (args.session_poll, max_polls, args.session_grace)
            )
            outcome = session_watch(
                version_fn=lambda: installed_version(args.asar),
                info_fn=main_process_info,
                pids_fn=blitz_pids,
                sync_fn=sync_pac,
                clear_cache_fn=clear_cache,
                stop_fn=stop_blitz,
                launch_fn=launch_with_pac,
                log_fn=log,
                poll_seconds=args.session_poll,
                max_polls=max_polls,
                grace_seconds=args.session_grace,
                started_version=started_version,
            )
            log("session watch finished: %s" % outcome)
        return 0

    # Phase 2: an update is in progress. Wait for it to land.
    log("update detected, watching for version change")
    deadline = time.time() + args.update_seconds
    changed = False
    app_closed = False
    while time.time() < deadline:
        current = installed_version(args.asar)
        if current and current != started_version:
            log("version changed %s -> %s" % (started_version, current))
            changed = True
            break
        if not blitz_pids():
            # Blitz quit so the installer can replace the app. Keep waiting for
            # the version on disk; the installer may take a while and relaunches
            # Blitz without our PAC argument.
            if not app_closed:
                log("Blitz closed, waiting for the installer to finish")
                app_closed = True
        time.sleep(args.poll)

    if not changed:
        log("update did not complete within %d s, exiting" % args.update_seconds)
        return 0

    if not sync_pac():
        return 1

    clear_cache()

    # Give the updater a moment to settle, then make sure the running instance
    # carries our PAC argument.
    time.sleep(10)
    if blitz_pids():
        stop_blitz()
    launch_with_pac()
    return 0


if __name__ == "__main__":
    sys.exit(main())
