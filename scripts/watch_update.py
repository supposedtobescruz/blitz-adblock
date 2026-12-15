#!/usr/bin/env python3
"""Watch a Blitz launch for a self-update and restart it with a fresh PAC.

Started (hidden) by launch_noads.ps1 right after Blitz is launched. It tails the
Blitz app log for the updater verdict:

  * "Update ... is not available"  -> no update (possibly after the rest of
     the boot window; an update marker anywhere in the window wins).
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
import signal
import shutil
import subprocess
import sys
import time

try:
    import msvcrt
except ImportError:  # pragma: no cover - non-Windows test doubles
    msvcrt = None  # type: ignore[assignment]

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

from logutil import rotate_log  # noqa: E402

PAC_URL = os.path.join(ROOT, "build", "blitz-pac-url.txt")
STATE = os.path.join(ROOT, "build", ".state.json")
WATCH_LOG = os.path.join(ROOT, "build", "update-watch.log")
# The lock lives at the BlitzNoAds root, outside the swappable app tree
# (grandparent of the build/log dir), so an install replacing the app dir
# cannot strand a stale lock or delete a live watcher's lock.
WATCH_LOCK = os.path.join(os.path.dirname(ROOT), ".update-watch.lock")
LEGACY_WATCH_LOCK = os.path.join(ROOT, "build", ".update-watch.lock")


def _env_path(env_name: str, *parts: str) -> str:
    """Build a path from an env var resolved at call time.

    A missing env var yields an absolute sentinel path that does not exist, so
    callers report "not found" instead of silently using a cwd-relative path.
    """
    base = os.environ.get(env_name)
    if not base:
        base = os.path.join(os.path.abspath(os.sep), "%s-unset" % env_name)
    return os.path.join(base, *parts)


def default_asar_path() -> str:
    return _env_path("LOCALAPPDATA", "Programs", "Blitz", "resources", "app.asar")


def default_exe_path() -> str:
    return _env_path("LOCALAPPDATA", "Programs", "Blitz", "Blitz.exe")


def default_app_log_path() -> str:
    return _env_path("APPDATA", "Blitz", "app.log")


# "checking for update failed" is ambiguous (transient), not a definitive none.
NO_UPDATE = ("is not available", "not available (latest version")
UPDATE_FOUND = ("found version", "downloading update", "update downloaded", "update available", "new version")

# One CIM query, same output shape as diagnose.PS_QUERY so the parser is shared.
# The IFEO wrapper launches the real exe as BlitzReal.exe; both names are Blitz.
PS_MAIN_PROCESS = r"""
$procs = @(Get-CimInstance Win32_Process -Filter "Name='Blitz.exe' OR Name='BlitzReal.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -notmatch '--type=' } |
    Sort-Object CreationDate)
if ($procs.Count -eq 0) { Write-Output 'NONE'; exit 0 }
foreach ($p in $procs) {
    Write-Output ('PID: ' + $p.ProcessId)
    Write-Output ('CREATED: ' + $p.CreationDate.ToString('yyyy-MM-ddTHH:mm:ss', [System.Globalization.CultureInfo]::InvariantCulture))
    Write-Output ('PAC: ' + [bool]($p.CommandLine -match '--proxy-pac-url=(?:"[^"]+"|[^\s"]+)'))
    Write-Output ('SERVER: ' + [bool]($p.CommandLine -match '--proxy-server=(?:"[^"]+"|[^\s"]+)'))
    Write-Output '---'
}
"""


def log(message: str) -> None:
    rotate_log(WATCH_LOG)
    try:
        os.makedirs(os.path.dirname(WATCH_LOG), exist_ok=True)
        with open(WATCH_LOG, "a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), message))
    except OSError:
        pass


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (ProcessLookupError, OSError):
        return False
    return True


_HELD_LOCKS: dict = {}
# The OS lock sits on a padding byte far past the content line: locking byte
# 0 would make the "<pid> <mode>" line unreadable to other processes (the
# launcher reads it for mode takeover), so the lock range starts at 4096 and
# the file is padded to just past it.
_LOCK_OFFSET = 4096


def _lock_bytes(fd: int) -> None:
    os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
    if msvcrt is not None:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:  # pragma: no cover - exercised only off Windows
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _read_lock_content(lock_path: str) -> tuple[int | None, str]:
    # os.open/read on purpose: the C-runtime open() refuses files carrying an
    # msvcrt lock elsewhere in the file, while the low-level read (like the
    # launcher's PowerShell read) sees the unlocked content line fine.
    fd = None
    try:
        fd = os.open(lock_path, os.O_RDONLY)
        text = os.read(fd, 4096).decode("utf-8", errors="replace").splitlines()[0].strip() if os.fstat(fd).st_size else ""
    except (OSError, IndexError):
        return None, ""
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
    if not text:
        return None, ""
    parts = text.split()
    try:
        pid = int(parts[0])
    except (ValueError, IndexError):
        return None, ""
    mode = parts[1].lower() if len(parts) > 1 else ""
    return pid, mode


def read_watch_lock(lock_path: str) -> tuple[int | None, str]:
    """Return ``(pid, mode)`` recorded in the watcher lock file."""
    return _read_lock_content(lock_path)


def _kill_pid(pid: int) -> None:
    # taskkill /F terminates exactly this pid. os.kill(SIGTERM) on Windows
    # can surface as a console control event to the holder's whole process
    # group (including this process when it spawned the holder), which
    # interrupted CI runs with KeyboardInterrupt mid-acquire.
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/F"],
            capture_output=True, timeout=10,
        )
        return
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        os.kill(pid, signal.SIGTERM)
    except (OSError, ValueError):
        pass


def acquire_singleton_lock(lock_path: str, mode: str = "pac") -> str | None:
    """Take the watcher singleton lock with an OS file lock held for life.

    The lock file content is ``"<pid> <mode>"``. Returns the path when this
    process owns the lock, or None when a live watcher with the same mode
    already holds it (the caller then exits 0 silently). A live holder with a
    different mode is killed best-effort and acquisition retried briefly
    (mode takeover); a stale/dead holder's lock is free at the OS level and
    is reclaimed immediately.
    """
    mode = (mode or "pac").lower()
    absolute = os.path.abspath(lock_path)
    if absolute in _HELD_LOCKS:
        return None
    parent = os.path.dirname(absolute)
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError:
        return None
    # Legacy lock inside the swappable build dir: ignored, removed best-effort.
    legacy = os.path.join(os.path.dirname(os.path.abspath(WATCH_LOG)), ".update-watch.lock")
    if os.path.abspath(legacy) != absolute:
        try:
            os.remove(legacy)
        except OSError:
            pass
    killed = False
    for _attempt in range(50):
        fd = None
        try:
            fd = os.open(absolute, os.O_CREAT | os.O_RDWR)
            try:
                if os.fstat(fd).st_size <= _LOCK_OFFSET:
                    os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
                    os.write(fd, b" ")
            except OSError:
                pass
            _lock_bytes(fd)
        except OSError:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            holder_pid, holder_mode = _read_lock_content(absolute)
            if holder_pid is not None and _pid_alive(holder_pid):
                if holder_mode and holder_mode != mode and not killed:
                    _kill_pid(holder_pid)
                    killed = True
                elif holder_mode == mode:
                    return None
                # Different/unknown mode holder is dying (or just killed):
                # fall through to the bounded retry.
            time.sleep(0.1)
            continue
        try:
            content = ("%d %s\n" % (os.getpid(), mode)).encode("ascii")
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, content)
            padding = (_LOCK_OFFSET + 1) - len(content)
            if padding > 0:
                os.write(fd, b" " * padding)
        except OSError:
            pass
        _HELD_LOCKS[absolute] = fd
        return lock_path
    return None


def release_singleton_lock(lock_path: str | None) -> None:
    if not lock_path:
        return
    absolute = os.path.abspath(lock_path)
    fd = _HELD_LOCKS.pop(absolute, None)
    if fd is not None:
        try:
            os.close(fd)
        except OSError:
            pass
    # The lock file itself is deliberately left in place: deleting it would
    # hand the next acquirer a different inode and break the OS lock. The
    # next acquire re-locks the same file and rewrites the content.


def read_since(path: str, offset: int) -> tuple[list[str], int]:
    """Return complete appended lines and the new offset.

    An unterminated trailing line is held back: the offset advances only past
    the last newline, so a verdict split across two reads is matched once the
    rest arrives. Rotation still restarts from zero.
    """
    try:
        size = os.path.getsize(path)
    except OSError:
        return [], offset
    if size < offset:
        offset = 0
    with open(path, "rb") as fh:
        fh.seek(offset)
        chunk = fh.read()
    newline = chunk.rfind(b"\n")
    if newline < 0:
        return [], offset
    complete = chunk[: newline + 1]
    return complete.decode("utf-8", errors="replace").splitlines(), offset + len(complete)


def classify(lines: list[str]) -> str | None:
    """Return the verdict for one chunk of log lines.

    Every line is examined: "update" outranks a "none" seen anywhere in the
    same chunk. "checking for update failed" is ignored, not treated as a
    definitive no-update.
    """
    verdict = None
    for line in lines:
        low = line.lower()
        if any(marker in low for marker in UPDATE_FOUND):
            return "update"
        if any(marker in low for marker in NO_UPDATE):
            verdict = "none"
    return verdict


def poll_boot_window(
    *,
    read_chunk,
    has_pids,
    sleep_fn,
    clock_fn,
    poll_seconds: float,
    boot_seconds: float,
) -> tuple[str | None, bool]:
    """Poll log chunks across the whole boot window for the updater verdict.

    ``read_chunk()`` returns the next chunk of log lines, ``has_pids()``
    reports whether any Blitz process is alive. Returns ``(verdict,
    closed_early)`` where verdict is ``"update"``, ``"none"`` or ``None``.

    Precedence spans the whole window, not one chunk: an update marker in
    any chunk wins over a ``"none"`` seen in an earlier chunk of the same
    launch, so a non-final ``"none"`` never ends the window immediately.
    ``"update"`` returns as soon as it is seen. ``closed_early`` is True
    when Blitz exited before the deadline (verdict is whatever was seen
    by then, possibly ``None``).
    """
    deadline = clock_fn() + boot_seconds
    verdict = None
    while clock_fn() < deadline:
        lines = read_chunk()
        if lines:
            chunk_verdict = classify(lines)
            if chunk_verdict == "update":
                return "update", False
            if chunk_verdict == "none":
                verdict = "none"
        if not has_pids():
            return verdict, True
        sleep_fn(poll_seconds)
    return verdict, False


def installed_version(asar_path: str | None = None) -> str | None:
    if asar_path is None:
        asar_path = default_asar_path()
    try:
        from sync_pac import blitz_version

        return blitz_version(asar_path)
    except Exception:  # noqa: BLE001 - version detection is best effort
        return None


BLITZ_IMAGE_NAMES = ("Blitz.exe", "BlitzReal.exe")


def blitz_pids() -> list[int]:
    pids = []
    for name in BLITZ_IMAGE_NAMES:
        try:
            out = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq %s" % name, "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=20,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        pattern = re.compile(r'"?%s"?,"(\d+)"' % re.escape(name), re.IGNORECASE)
        for line in out.splitlines():
            match = pattern.match(line.strip())
            if match:
                pids.append(int(match.group(1)))
    return pids


def stop_blitz() -> None:
    log("stopping Blitz processes before restart")
    for name in BLITZ_IMAGE_NAMES:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/IM", name],
                capture_output=True,
                timeout=60,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log("taskkill for %s failed (continuing): %s" % (name, exc))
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
            ["powershell", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", script],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if result.stdout.strip():
            log("cache: %s" % result.stdout.strip())
    except (OSError, subprocess.SubprocessError) as exc:
        log("cache clear error: %s" % exc)


def launch_with_pac() -> None:
    exe = default_exe_path()
    try:
        with open(PAC_URL, encoding="ascii") as fh:
            url = fh.read().strip()
    except OSError as exc:
        log("cannot read PAC URL: %s" % exc)
        return
    if not os.path.exists(exe):
        log("Blitz.exe missing: %s" % exe)
        return
    subprocess.Popen(
        [exe, '--proxy-pac-url="%s"' % url, "--disable-quic"],
        close_fds=True,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
    )
    log("relaunched Blitz with fresh PAC")


def launch_via_launcher(proxy_mode: bool = False) -> bool:
    """Restart Blitz through launch_noads.ps1 instead of launching it here.

    Proxy-mode restarts must go through the launcher: only it starts a fresh
    local proxy, records its port, and only then launches Blitz. The mode is
    carried by env BLITZ_NOADS_USE_PROXY=1, which the launcher honors as if
    -UseLocalProxy had been passed (a watcher restart cannot pass switches
    the user originally used). PAC mode simply clears that variable.
    """
    script = os.path.join(HERE, "launch_noads.ps1")
    if not os.path.exists(script):
        log("launcher missing, cannot restart via launcher: %s" % script)
        return False
    env = dict(os.environ)
    if proxy_mode:
        env["BLITZ_NOADS_USE_PROXY"] = "1"
    else:
        env.pop("BLITZ_NOADS_USE_PROXY", None)
    try:
        subprocess.Popen(
            [
                "powershell", "-NoProfile", "-ExecutionPolicy", "RemoteSigned",
                "-File", script,
            ],
            env=env,
            close_fds=True,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
        )
    except OSError as exc:
        log("launcher restart failed: %s" % exc)
        return False
    log(
        "restarted Blitz via launcher (%s mode)"
        % ("proxy" if proxy_mode else "PAC")
    )
    return True


def restart_blitz(proxy_mode: bool = False) -> None:
    """Restart after an update, preserving the launch mode.

    Proxy mode goes through the launcher (see launch_via_launcher); PAC
    mode keeps the direct relaunch. Limitation, honestly: a watcher spawned
    by that nested launcher launch hits the singleton lock while this
    watcher is still finishing and exits, so update protection for the
    relaunched instance resumes at the next launcher click.
    """
    if proxy_mode and launch_via_launcher(proxy_mode=True):
        return
    if proxy_mode:
        log("WARNING: proxy-mode launcher restart failed; falling back to PAC relaunch")
    launch_with_pac()


def process_age_seconds(created: str, now: float | None = None) -> float | None:
    """Age of a process from the CREATED stamp, or None.

    The CIM query now formats the timestamp invariant ISO; legacy space-
    separated stamps are still accepted.
    """
    if not created:
        return None
    started = None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            started = time.mktime(time.strptime(created, fmt))
            break
        except (ValueError, OverflowError):
            continue
    if started is None:
        return None
    return max(0.0, (time.time() if now is None else now) - started)


def summarize_main_processes(infos: list[dict]) -> dict | None:
    """Collapse every main instance into one decision dict.

    With IFEO a Blitz.exe main and a BlitzReal.exe main can coexist. The
    summary must not judge by the oldest instance alone: if any instance
    lacks the PAC, ``has_pac`` is False and the age is that of the youngest
    PAC-less instance (the updater's fresh relaunch when one exists). With
    no PAC-less instance, ``has_pac`` is True only when every instance has
    it; unknown flags stay unknown.
    """
    if not infos:
        return None
    # An instance is unprotected only when it has neither the PAC nor a
    # proxy-server switch; a live proxy-server instance is already filtered.
    pacless = [
        info for info in infos
        if info.get("has_pac") is False and info.get("has_proxy_server") is not True
    ]
    if pacless:
        def _age_key(info: dict) -> float:
            age = info.get("age_seconds")
            return age if age is not None else float("inf")

        chosen = min(pacless, key=_age_key)
        return {
            "pid": chosen.get("pid"),
            "has_pac": False,
            "has_proxy_server": chosen.get("has_proxy_server"),
            "age_seconds": chosen.get("age_seconds"),
        }
    if any(
        info.get("has_pac") is None and info.get("has_proxy_server") is not True
        for info in infos
    ):
        first = infos[0]
        return {
            "pid": first.get("pid"),
            "has_pac": None,
            "has_proxy_server": first.get("has_proxy_server"),
            "age_seconds": first.get("age_seconds"),
        }
    ages = [info.get("age_seconds") for info in infos if info.get("age_seconds") is not None]
    return {
        "pid": infos[0].get("pid"),
        "has_pac": True,
        "age_seconds": min(ages) if ages else None,
    }


def main_processes_info() -> list[dict]:
    """Return one {pid, has_pac, age_seconds} dict per Blitz main process.

    One powershell CIM query with a 15 s timeout. Any failure (no process,
    powershell missing, unparsable output) returns an empty list; this never
    raises so the session loop can fall back to the safe "defer" decision.
    """
    try:
        from diagnose import parse_main_processes
    except Exception:  # noqa: BLE001 - optional sibling module
        return []

    exe = shutil.which("powershell") or "powershell"
    try:
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", PS_MAIN_PROCESS],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if proc.returncode != 0:
        return []
    try:
        parsed = parse_main_processes(proc.stdout)
    except Exception:  # noqa: BLE001 - parsing is best effort
        return []
    return [
        {
            "pid": info.get("pid"),
            "has_pac": info.get("has_pac"),
            "has_proxy_server": info.get("has_proxy_server"),
            "age_seconds": process_age_seconds(info.get("created", "")),
        }
        for info in parsed
    ]


def main_process_info() -> dict | None:
    """Return the summarized {pid, has_pac, age_seconds} across all mains.

    See :func:`summarize_main_processes`: any PAC-less instance makes the
    summary PAC-less, judged by the youngest PAC-less instance's age.
    """
    return summarize_main_processes(main_processes_info())


def decide_on_version_change(
    *,
    version_changed: bool,
    has_pac: bool | None,
    process_age_seconds: float | None,
    grace_seconds: float,
    has_proxy_server: bool | None = None,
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
    if has_pac is True or has_proxy_server is True:
        return "none"
    if has_pac is False:
        if process_age_seconds is not None and process_age_seconds < grace_seconds:
            return "restart"
        return "defer"
    return "defer"


def decide_on_processes(
    *,
    version_changed: bool,
    processes: list[dict] | None,
    grace_seconds: float,
) -> str:
    """``decide_on_version_change`` over every coexisting main instance.

    Each entry is a ``{has_pac, age_seconds}`` dict. Any PAC-less instance
    triggers the fix path: restart only when a PAC-less instance is young
    (the updater just relaunched it); a PAC-less instance that is an
    established session, or any unknown state, defers. All instances with
    the PAC means ``"none"``. Restarting an established session is never
    allowed, whichever instance would be judged.
    """
    if not version_changed:
        return "none"
    if not processes:
        return "defer"
    pacless = [
        p for p in processes
        if p.get("has_pac") is False and p.get("has_proxy_server") is not True
    ]
    if pacless:
        for process in pacless:
            age = process.get("age_seconds")
            if age is not None and age < grace_seconds:
                return "restart"
        return "defer"
    if any(
        p.get("has_pac") is None and p.get("has_proxy_server") is not True
        for p in processes
    ):
        return "defer"
    return "none"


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
            if isinstance(info, list):
                # Every coexisting main counts: one young PAC-less instance
                # restarts even when an older PAC'd main is also present.
                decision = decide_on_processes(
                    version_changed=True,
                    processes=info,
                    grace_seconds=grace_seconds,
                )
            else:
                decision = decide_on_version_change(
                    version_changed=True,
                    has_pac=info.get("has_pac"),
                    process_age_seconds=info.get("age_seconds"),
                    grace_seconds=grace_seconds,
                    has_proxy_server=info.get("has_proxy_server"),
                )
            if decision == "restart":
                log_fn(
                    "session watch: version %s -> %s, young PAC-less process; "
                    "rebuilding PAC and restarting" % (started_version, current)
                )
                if not sync_fn():
                    log_fn(
                        "session watch: PAC rebuild failed; deferring restart "
                        "to the next launcher start"
                    )
                    return "deferred"
                stop_fn()
                clear_cache_fn()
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


def _main_impl() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--asar", default=None)
    ap.add_argument("--log", default=None)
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
    ap.add_argument("--proxy-mode", action="store_true")
    ap.add_argument("--disable", action="store_true")
    args = ap.parse_args()

    if args.disable:
        return 0

    if args.asar is None:
        args.asar = default_asar_path()
    if args.log is None:
        args.log = default_app_log_path()

    started_version = installed_version(args.asar)
    if not started_version:
        log("cannot read installed version, exiting")
        return 0

    log("watching launch, version %s" % started_version)

    # Phase 1: wait for the updater verdict in the app log. Precedence spans
    # the whole boot window: a "none" chunk does not end phase 1, because a
    # later chunk of the same launch can still report a found update.
    offset_state = {"offset": max(0, args.since_bytes)}

    def _read_chunk() -> list[str]:
        lines, offset_state["offset"] = read_since(args.log, offset_state["offset"])
        return lines

    verdict, closed_early = poll_boot_window(
        read_chunk=_read_chunk,
        has_pids=lambda: bool(blitz_pids()),
        sleep_fn=time.sleep,
        clock_fn=time.time,
        poll_seconds=args.poll,
        boot_seconds=args.boot_seconds,
    )
    if closed_early and verdict is None:
        log("Blitz closed before the updater verdict, exiting")
        return 0
        time.sleep(args.poll)

    if verdict != "update":
        log("no pending update (%s), exiting" % (verdict or "no verdict"))
        if verdict in ("none", None) and args.session:
            # Blitz checks for updates hourly. Keep watching the version for the
            # rest of the session, but only a freshly relaunched PAC-less
            # process is restarted (see decide_on_version_change). A None
            # verdict (boot window expired undecided while Blitz stayed
            # alive; the app-closed case already returned above) falls back
            # to this same version-only polling instead of silently dropping
            # protection when the updater log wording changes.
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
                info_fn=main_processes_info,
                pids_fn=blitz_pids,
                sync_fn=sync_pac,
                clear_cache_fn=clear_cache,
                stop_fn=stop_blitz,
                launch_fn=lambda: restart_blitz(proxy_mode=args.proxy_mode),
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
        log("PAC rebuild failed; deferring restart to the next launcher start")
        return 0

    # Give the updater a moment to settle, then make sure the running instance
    # carries our PAC argument. Order: sync (above) -> stop -> clear -> launch,
    # so the cache clear runs with Blitz stopped and its dirs unlocked.
    time.sleep(10)
    if blitz_pids():
        stop_blitz()
    clear_cache()
    restart_blitz(proxy_mode=args.proxy_mode)
    return 0


def main() -> int:
    # Singleton: repeated launcher invocations must not spawn overlapping
    # watchers. A second instance exits 0 silently (no log line, no work).
    # A holder with a different mode (pac vs proxy) is taken over inside
    # acquire_singleton_lock, so the newest launcher wins.
    mode = "proxy" if "--proxy-mode" in sys.argv else "pac"
    lock_path = acquire_singleton_lock(WATCH_LOCK, mode=mode)
    if lock_path is None:
        return 0
    try:
        return _main_impl()
    finally:
        release_singleton_lock(lock_path)


if __name__ == "__main__":
    sys.exit(main())
