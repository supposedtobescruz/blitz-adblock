#!/usr/bin/env python3
"""Print an informational diagnostic report for a BlitzNoAds install.

The report is plain text and safe to paste into a public issue: it lists
paths, versions, sizes, ages, process flags and the last log lines, but never
the contents of the PAC files or a netlog (netlogs contain full URLs).

Usage:
    python scripts\\diagnose.py
    python scripts\\diagnose.py --build-dir build --domains domains.txt

Exit codes: 0 = report printed (even when parts are unknown), 2 = bad args.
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

DEFAULT_BUILD = os.path.join(ROOT, "build")
DEFAULT_DOMAINS = os.path.join(ROOT, "domains.txt")


def _env_path(env_name: str, *parts: str) -> str:
    """Build a path from an env var resolved at call time.

    A missing env var yields an absolute sentinel path that does not exist, so
    callers report "missing" instead of silently using a cwd-relative path.
    """
    base = os.environ.get(env_name)
    if not base:
        base = os.path.join(os.path.abspath(os.sep), "%s-unset" % env_name)
    return os.path.join(base, *parts)


def default_asar_path() -> str:
    return _env_path("LOCALAPPDATA", "Programs", "Blitz", "resources", "app.asar")


def default_exe_path() -> str:
    return _env_path("LOCALAPPDATA", "Programs", "Blitz", "Blitz.exe")


TAIL_BYTES = 65536
TAIL_LINES = 5

# Runs in one hidden powershell. Prints a small key/value block so the parser
# below stays format-tolerant and unit-testable without a real Blitz.
# The IFEO wrapper launches the real exe as BlitzReal.exe; both names are Blitz.
PS_QUERY = r"""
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


def command_line_has_proxy_switch_value(command_line: str, switch: str) -> bool:
    """True only for ``--name=<non-empty value>`` (quoted or bare).

    Mirrors the check baked into ``PS_QUERY``/``PS_MAIN_PROCESS``: a bare
    switch, an empty value, ``--name=""`` or a longer ``--name-suffix`` switch
    must not be mistaken for a usable proxy option. Case-insensitive.
    """
    if not command_line or not switch:
        return False
    pattern = r"--" + re.escape(switch) + r'=(?:"[^"]+"|[^\s"]+)'
    return re.search(pattern, command_line, re.IGNORECASE) is not None


_URL_RE = re.compile(r"https?://[^\s\"'<>\)\]]+", re.IGNORECASE)
_USERS_RE = re.compile(
    r"[A-Za-z]:[\\/]Users[\\/][^\\/\"']+?(?=[\\/\"'\t]|$)", re.IGNORECASE
)


def redact_output(text: str) -> str:
    """Make report text paste-safe: hide the user profile segment and URLs.

    A ``C:\\Users\\<name>`` prefix (or the actual home directory) becomes
    ``%USERPROFILE%`` and every http(s) URL is replaced wholesale, so neither
    a username nor a URL host/path/query can leak into a pasted report.
    Forward-slash drive paths are normalized to backslashes before the home
    replacement so a ``C:/Users/<name>`` report line cannot leak either, and
    a username containing spaces is consumed up to the next separator. Only
    drive-letter path tokens are normalized, so prose slashes survive.
    """
    # URLs first: slash normalization below would break the URL pattern.
    text = _URL_RE.sub("<url-redacted>", text)
    text = re.sub(
        r"[A-Za-z]:[^\s\"']*",
        lambda match: match.group(0).replace("/", "\\"),
        text,
    )
    home = os.path.expanduser("~").replace("/", "\\")
    if home and os.path.basename(home):
        text = re.sub(re.escape(home), "%USERPROFILE%", text, flags=re.IGNORECASE)
    text = _USERS_RE.sub("%USERPROFILE%", text)
    return text


def _short_error(exc: BaseException) -> str:
    text = ("%s: %s" % (type(exc).__name__, exc)).replace("\r", " ").replace("\n", " ")
    return text[:200]


def _first_line(text: str) -> str:
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:120]
    return ""


def _yesno(value: bool) -> str:
    return "yes" if value else "no"


def _age_minutes(path: str) -> int:
    try:
        return max(0, int((time.time() - os.path.getmtime(path)) // 60))
    except OSError:
        return 0


def describe_file(path: str) -> str:
    """``path (N bytes, M min old)`` or ``path (missing)``."""
    if not os.path.exists(path):
        return "%s (missing)" % path
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        return "%s (unreadable: %s)" % (path, _short_error(exc))
    return "%s (%d bytes, %d min old)" % (path, size, _age_minutes(path))


def tail_lines(path: str, count: int = TAIL_LINES, limit: int = TAIL_BYTES) -> list[str]:
    """Return up to ``count`` trailing lines, reading at most ``limit`` bytes."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(max(0, size - limit))
            data = fh.read()
    except OSError:
        return []
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if not lines:
        return []
    return lines[-count:] if count > 0 else []


def _flag_value(text_value: str | None) -> bool:
    return bool(text_value) and text_value.lower() in ("true", "1")


def parse_main_processes(text: str) -> list[dict]:
    """Parse every PS_QUERY block (one per main process, oldest first).

    With IFEO a Blitz.exe main and a BlitzReal.exe main can coexist, so the
    query reports all of them. A legacy single block without the ``---``
    separator parses as a one-element list. Empty list when no main process
    was reported.
    """
    if not text:
        return []
    processes: list[dict] = []
    current: dict | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == "---":
            current = None
            continue
        match = re.match(r"PID:\s*(\d+)\s*$", stripped, re.IGNORECASE)
        if match:
            current = {
                "pid": int(match.group(1)),
                "created": "",
                "has_pac": False,
                "has_proxy_server": False,
            }
            processes.append(current)
            continue
        if current is None:
            continue
        match = re.match(r"CREATED:\s*(.+?)\s*$", stripped, re.IGNORECASE)
        if match:
            current["created"] = match.group(1)
            continue
        match = re.match(r"PAC:\s*(true|false|1|0)\s*$", stripped, re.IGNORECASE)
        if match:
            current["has_pac"] = _flag_value(match.group(1))
            continue
        match = re.match(r"SERVER:\s*(true|false|1|0)\s*$", stripped, re.IGNORECASE)
        if match:
            current["has_proxy_server"] = _flag_value(match.group(1))
    return processes


def parse_main_process(text: str) -> dict | None:
    """Parse the first PS_QUERY block. None when no main process was reported.

    Kept for callers that only need one instance; prefer
    :func:`parse_main_processes` when every coexisting main matters.
    """
    processes = parse_main_processes(text)
    return processes[0] if processes else None


def query_main_process(timeout: float = 15.0) -> str | None:
    """Run the one CIM query. None when powershell itself failed."""
    exe = shutil.which("powershell") or "powershell"
    try:
        proc = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-Command", PS_QUERY],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def collect_blitz(exe: str, asar: str) -> list[str]:
    lines = ["== Blitz ==", "  exe: %s" % describe_file(exe), "  asar: %s" % describe_file(asar)]
    try:
        from sync_pac import blitz_version

        version = blitz_version(asar)
    except Exception as exc:  # noqa: BLE001 - diagnostics must continue
        version = "unknown (%s)" % _short_error(exc)
    lines.append("  version: %s" % version)
    return lines


def collect_pac(build_dir: str, domains_path: str) -> list[str]:
    lines = ["== PAC / domains =="]
    lines.append("  pac url: %s" % describe_file(os.path.join(build_dir, "blitz-pac-url.txt")))

    state_path = os.path.join(build_dir, ".state.json")
    if not os.path.exists(state_path):
        lines.append("  state: %s (missing)" % state_path)
    else:
        try:
            with open(state_path, encoding="utf-8") as fh:
                state = json.load(fh)
            if not isinstance(state, dict):
                raise ValueError("top-level JSON is %s, not an object" % type(state).__name__)
            lines.append(
                "  state: %s (version %s, %s domains)"
                % (state_path, state.get("version", "?"), state.get("domain_count", "?"))
            )
        except (OSError, ValueError) as exc:
            lines.append("  state: %s (unreadable: %s)" % (state_path, _short_error(exc)))

    try:
        from make_pac import load_domains

        domains = load_domains(domains_path)
        lines.append("  domains: %s (%d entries)" % (domains_path, len(domains)))
    except Exception as exc:  # noqa: BLE001 - diagnostics must continue
        lines.append("  domains: %s (error: %s)" % (domains_path, _short_error(exc)))
    return lines


def collect_running(text: str | None) -> list[str]:
    lines = ["== Running Blitz =="]
    if text is None:
        lines.append("  unknown (powershell query failed)")
        return lines
    stripped = text.strip()
    if not stripped:
        lines.append("  unknown (empty powershell output)")
        return lines
    if stripped.splitlines()[0].strip().upper() == "NONE":
        lines.append("  no Blitz main process running")
        return lines

    infos = parse_main_processes(text)
    if not infos:
        lines.append("  unknown (%s)" % _first_line(stripped))
        return lines
    if len(infos) == 1:
        info = infos[0]
        lines.append("  pid %d, started %s" % (info["pid"], info["created"] or "unknown"))
        lines.append("  --proxy-pac-url: %s" % _yesno(info["has_pac"]))
        lines.append("  --proxy-server: %s" % _yesno(info["has_proxy_server"]))
        return lines
    # Multiple mains can coexist (Blitz.exe + BlitzReal.exe under IFEO);
    # list every instance so a PAC-less one is not hidden behind the oldest.
    lines.append("  %d Blitz main processes running" % len(infos))
    for info in infos:
        lines.append(
            "  pid %d, started %s, --proxy-pac-url: %s, --proxy-server: %s"
            % (
                info["pid"],
                info["created"] or "unknown",
                _yesno(info["has_pac"]),
                _yesno(info["has_proxy_server"]),
            )
        )
    return lines


def _count_state_entries(state: dict, key: str) -> tuple[int, str | None]:
    """Return (count, note). A non-list value is unknown, never a crash."""
    value = state.get(key)
    if value is None:
        return 0, None
    if isinstance(value, list):
        return len(value), None
    return 0, "%s: unknown (unexpected type %s, expected a list)" % (
        key,
        type(value).__name__,
    )


def collect_wiring(build_dir: str) -> list[str]:
    lines = ["== Wiring =="]
    state_path = os.path.join(build_dir, "wiring-state.json")
    if not os.path.exists(state_path):
        lines.append("  state: %s (missing)" % state_path)
    else:
        try:
            with open(state_path, encoding="utf-8") as fh:
                state = json.load(fh)
            if not isinstance(state, dict):
                lines.append(
                    "  state: %s (unreadable: top-level JSON is %s, expected object)"
                    % (state_path, type(state).__name__)
                )
            else:
                shortcuts, shortcut_note = _count_state_entries(state, "shortcuts")
                run_values, run_note = _count_state_entries(state, "runValues")
                lines.append(
                    "  state: %s (%d shortcuts, %d Run values)"
                    % (state_path, shortcuts, run_values)
                )
                for note in (shortcut_note, run_note):
                    if note:
                        lines.append("  note: %s" % note)
        except (OSError, ValueError) as exc:
            lines.append("  state: %s (unreadable: %s)" % (state_path, _short_error(exc)))
    lines.append(
        "  live check: powershell -ExecutionPolicy RemoteSigned -File "
        "scripts\\retarget_shortcuts.ps1 -DryRun"
    )
    return lines


def collect_logs(build_dir: str) -> list[str]:
    lines = ["== Logs =="]
    for name in ("sync.log", "update-watch.log"):
        path = os.path.join(build_dir, name)
        if not os.path.exists(path):
            lines.append("  %s (missing)" % path)
            continue
        tail = tail_lines(path)
        if not tail:
            lines.append("  %s (empty)" % path)
            continue
        lines.append("  %s (last %d lines):" % (redact_output(path), len(tail)))
        for line in tail:
            lines.append("    " + redact_output(line))
    return lines


def collect_python() -> list[str]:
    return [
        "== Python ==",
        "  executable: %s" % sys.executable,
        "  version: %s" % sys.version.split()[0],
    ]


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Print a paste-safe BlitzNoAds diagnostic report."
    )
    ap.add_argument("--build-dir", default=DEFAULT_BUILD)
    ap.add_argument("--domains", default=DEFAULT_DOMAINS)
    ap.add_argument("--asar", default=None)
    ap.add_argument("--exe", default=None)
    ap.add_argument("--timeout", type=float, default=15.0)
    args = ap.parse_args()

    asar = args.asar if args.asar is not None else default_asar_path()
    exe = args.exe if args.exe is not None else default_exe_path()

    build_dir = os.path.abspath(args.build_dir)
    sections = [
        collect_blitz(exe, asar),
        collect_pac(build_dir, args.domains),
        collect_running(query_main_process(args.timeout)),
        collect_wiring(build_dir),
        collect_logs(build_dir),
        collect_python(),
    ]

    out: list[str] = []
    for index, section in enumerate(sections):
        if index:
            out.append("")
        out.extend(section)
    print(redact_output("\n".join(out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
