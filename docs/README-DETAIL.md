# blitz-adblock — detailed manual

> This is the detailed/full version of the README. For the short overview,
> quick start and links, see [../README.md](../README.md). Paths below are
> relative to the repository root unless they are links.

Research notes and tooling for blocking the in-app advertising stack of the
[Blitz.gg](https://blitz.gg) desktop client on Windows, **scoped to Blitz only**
(no system-wide DNS or hosts changes are required for the PAC approach).

The motivation is performance, not philosophy: while Blitz idles in the
background it keeps the Aditude / Kueez / Primis / Google Ad Manager stack alive,
spawning dozens of bid requests and cookie-sync pixels per minute. On a machine
that is also running a game this shows up as background CPU load and frame-time
spikes.

## What is in here

| Path | Purpose |
|---|---|
| `domains.txt` | 426 ad, SSP and tracker domains observed in Blitz network traffic and cookies |
| `data/public_suffix_list.dat` | Vendored Public Suffix List snapshot (MPL-2.0) used for eTLD+1 collapsing |
| `docs/findings.md` ([link](findings.md)) | How the analysis was done, what was measured, what failed and why |
| `scripts/make_pac.py` | Builds PAC files (full + compact) and the `data:` URL variant |
| `scripts/make_pac.ps1` | PowerShell port of `make_pac.py` for machines without Python (byte-identical output) |
| `scripts/update_psl.py` | Refreshes the vendored Public Suffix List snapshot |
| `scripts/sync_pac.py` | Rebuilds the PAC when the Blitz version or domain list changes |
| `scripts/watch_update.py` | Watches one launch for a Blitz update, rebuilds PAC, restarts Blitz |
| `scripts/diagnose.py` | Prints a paste-safe diagnostic report: versions, PAC age, running-process flags, recent log lines |
| `scripts/log_rotate.ps1` | Dot-sourceable log rotation helper used by the launcher (1 MB, 3 backups) |
| `scripts/logutil.py` | Same rotation policy for the Python watcher log |
| `scripts/launch_noads.ps1` | Starts Blitz with the PAC (default, syncing first) or the optional local proxy, process-scoped |
| `scripts/python_resolve.ps1` | Finds a real Python 3 (`py` launcher or `python.exe`), rejecting the Microsoft Store stub |
| `scripts/local_proxy.py` | Opt-in loopback filtering proxy behind `launch_noads.ps1 -UseLocalProxy` |
| `scripts/make_shortcut.ps1` | Creates the desktop launcher shortcut |
| `scripts/retarget_shortcuts.ps1` | Routes existing Blitz icons and the autostart Run value through the launcher |
| `scripts/repair_shortcuts.ps1` | Silently restores the launcher wiring if a Blitz update reset the icons |
| `scripts/wiring_state.ps1` | Shared helpers for the `build\wiring-state.json` original-value state |
| `scripts/uninstall.ps1` | Restores the original shortcut/Run wiring and optionally reverts the hosts block |
| `scripts/clear_cache.ps1` | Moves Blitz Cache/Code Cache/Service Worker aside so cached ad creatives cannot render |
| `scripts/verify.py` | Launches Blitz with the PAC, measures blocked ad requests and prints PASS/FAIL/INCONCLUSIVE |
| `scripts/discover_domains.py` | Scans the Blitz cookie DB and netlog (read-only) for unlisted hosts and flags stale list entries for review |
| `scripts/hosts_apply.ps1` | System-wide hosts file block (works, but affects every app) |
| `scripts/hosts_revert.ps1` | Removes the managed hosts block |
| `scripts/asar_inject.py` | asar rebuilder / injector; **experimental, rejected**, see findings |

## Status

- PAC blocking is the only Blitz-scoped approach that demonstrably loads. Chromium
  in this build accepts a `data:` PAC URL passed via `--proxy-pac-url`; a `file://`
  PAC URL is ignored because the PAC fetcher runs in the network sandbox.
  Ad requests are then routed to `127.0.0.1:10009` (a port nothing listens on) and fail fast.
- The full end-to-end proof (every ad request failing, Blitz fully functional) was
  not reproduced cleanly in netlog, so treat the PAC path as **best effort**.
- The hosts file approach is verifiably effective (all ad requests fail with
  `net_error -105`) but it is global: it also blocks those domains for your
  browser and every other app.
- Patching `app.asar` does not work. The app exits with `crash.log` = `E6 Error.`
  when the entry bundle changes, even with recomputed integrity metadata.

## Prerequisites

- Windows 10 or 11.
- Blitz installed at the default per-user path
  (`%LOCALAPPDATA%\Programs\Blitz\Blitz.exe`). A different install location
  works too: pass `-Exe` to `launch_noads.ps1`.
- Python 3.9 or newer for the default PAC workflow (`make_pac.py`,
  `sync_pac.py`, `watch_update.py`, `verify.py`). Install it from
  https://www.python.org/downloads/; both the `py` launcher and a real
  `python.exe` on `PATH` are detected. The Microsoft Store `python.exe`
  App Execution Alias is a stub and is rejected - install the python.org
  build and, if needed, turn the alias off under Settings > Apps > Advanced
  app settings > App execution aliases.
- PowerShell 5.1 or newer (the one bundled with Windows 10/11 is fine).

## Usage

### Installer (Setup.exe)

For a normal app-style install, download `BlitzNoAds-Setup-<version>.exe` from
the [Releases](https://github.com/supposedtobescruz/blitz-adblock/releases)
page and double-click it. Windows shows a UAC prompt (the installer elevates to
write the shortcut wiring); accept it.

What it does:

- extracts the bundled app to `%LOCALAPPDATA%\BlitzNoAds\app` (no system-wide
  files are added);
- generates the PAC, retargets the existing Blitz shortcuts and the autostart
  `Run` value through `launch_noads.ps1`, and creates a
  `Blitz (no ads)` desktop shortcut;
- registers an uninstall entry under
  `HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\BlitzNoAds`, so
  **Settings > Apps > Installed apps > Blitz NoAds > Uninstall** restores the
  original wiring via `scripts\uninstall.ps1`. The app folder under
  `%LOCALAPPDATA%\BlitzNoAds\app` can then be deleted manually.

The exe is unsigned, so SmartScreen may show "Windows protected your PC". Choose
**More info > Run anyway** only if you built it yourself or trust the release
source. To build it locally, run
`powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1`; the
output lands in `build\installer\`.

### Clean.exe (standalone remover)

`BlitzNoAds-Clean-<version>.exe` removes the install, wiring and shortcuts
even when the app folder is already gone; Blitz itself is left installed.
An interactive double-click opens a GUI; `--no-gui` keeps the console flow
with its prompts, `--silent` skips every prompt (used by the auto-updater),
and `--dry-run` prints the plan and changes nothing. `--silent` never wipes
Blitz caches unless `BLITZ_NOADS_CACHE_WIPE=1` is set.

### Wrapper and IFEO update protection

Setup ships `BlitzNoAdsWrapper.exe` (`installer/BlitzNoAdsWrapper.cs`) and,
on by default, registers it as the Image File Execution Options (IFEO)
`Debugger` for `Blitz.exe` in both registry views (`-SkipIfeo` opts out; the
choice is remembered). When Blitz relaunches itself after an update, Windows
starts the wrapper instead; the wrapper spawns the real `BlitzReal.exe`
hardlink next to the installed app, so the launch still goes through the
blocking path with no manual re-retargeting. A `Debugger` value owned by
another tool is never overwritten.

### Blitz-scoped PAC

1. Generate the PAC artifacts from the domain list:

   ```powershell
   python scripts\make_pac.py
   ```

   Output goes to `build\`: `blitz.pac` (readable), `blitz-min.pac` (compact
   regex), `blitz-pac-url.txt` (percent-encoded `data:` URL, ~6.1k characters).

   No Python installed? `powershell -ExecutionPolicy Bypass -File
   scripts\make_pac.ps1` writes byte-identical files.

2. Create a desktop shortcut that starts Blitz with the PAC:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\make_shortcut.ps1
   ```

   The shortcut runs `scripts\launch_noads.ps1` with a hidden window and passes
   `--proxy-pac-url="<data URL>" --disable-quic` to `Blitz.exe`. A `.lnk`
   argument field is limited to 260 characters, so the PAC URL is read at launch
   time instead of being stored in the shortcut. QUIC is disabled because UDP
   traffic cannot traverse an HTTP proxy, which would otherwise bypass the PAC.

   Launch Blitz through that shortcut. The argument applies to this process tree
   only; nothing else on the system is affected.

3. Route every other Blitz icon through the launcher:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1
   ```

   This rewrites the desktop shortcut, Start Menu entry, taskbar pin and the
   `HKCU\...\Run` autostart value so they call `launch_noads.ps1` instead of
   `Blitz.exe`. Without it, launching from an untouched icon (or at login) starts
   Blitz without the PAC, which is how ads come back after an update. First-seen
   originals are recorded in `build\wiring-state.json`; `-DryRun` shows what
   would change without writing the state file.

   If Blitz is already running without the PAC, `launch_noads.ps1` restarts it
   once so the block applies. A running instance that uses an older PAC is
   restarted the same way.

4. To verify, resolve a known ad host and check that Blitz traffic to it fails:

   ```powershell
   Resolve-DnsName securepubads.g.doubleclick.net
   ```

   DNS still resolves (the PAC decides, not DNS). For a full end-to-end check,
   run `python scripts\verify.py`; it launches Blitz, collects a netlog and
   reports blocked vs. successful ad requests. A PASS needs at least 5 ad
   requests with every one blocked and a working Blitz CDN path; fewer ad
   requests print INCONCLUSIVE (exit code 3) instead of a false PASS.

### Uninstall / restore the original wiring

`retarget_shortcuts.ps1` and `repair_shortcuts.ps1` record the first original
target of each shortcut and Run value in `build\wiring-state.json` before
changing it. This JSON state replaces the old append-only
`build\shortcut-backup.txt` / `build\autostart-backup.txt` files, which are no
longer written and are ignored.

```powershell
# preview only
powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1 -DryRun
# restore
powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1
```

What it does:

- restores only shortcuts and Run values that still point at
  `launch_noads.ps1`; anything changed manually in the meantime is skipped with
  a warning instead of being overwritten;
- deletes the generated desktop `Blitz (no ads).lnk` when present;
- leaves missing items and missing registry values alone with a note;
- after a clean run, renames the state file to
  `wiring-state.restored-<timestamp>.json` as an audit trail, so a second run
  prints `nothing to restore` and exits 0;
- the optional hosts block is **not** removed by default. If a managed block is
  detected the script prints a note; pass `-RevertHosts` from an elevated shell
  to remove it. A hosts revert failure (for example without elevation) prints a
  warning and increments the failure count: the remaining shortcut/registry
  restore continues, but the state file is **not** archived and the script
  exits 1.

### Optional: local proxy mode

The PAC path above stays the default. An opt-in prototype routes Blitz through
a small loopback filtering proxy instead, which sees every `CONNECT host:port`
line and can log blocked hosts:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1 -UseLocalProxy
# optional fixed port; 0 (default) lets the launcher pick a free loopback port
powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1 -UseLocalProxy -ProxyPort 18080
```

The launcher starts `scripts\local_proxy.py` hidden, waits until it accepts
connections on `127.0.0.1:<port>`, and only then starts Blitz with
`--proxy-server=127.0.0.1:<port> --disable-quic`. If the proxy cannot bind or
answer, Blitz is **not** started (fail-closed). The proxy watches `Blitz.exe`
and exits after it disappears; a 12-hour hard cap bounds orphan lifetime.
Logs go to `build\local-proxy.log` (plus the hidden process output in
`build\local-proxy.out` / `.err`). The proxy also runs standalone:

```powershell
python scripts\local_proxy.py --port 18080 --log build\local-proxy.log
```

It prints `PORT <n>` on stdout when `--port 0` is used. Blocked hosts are
resolved with the same suffix/registrable-domain rules as `make_pac.py`; the
Blitz allowlist (`blitz.gg`, `blitzapp.gg`, `iesdev.com`,
`championselect.net`) always wins.

**Threat model.** The proxy binds only to `127.0.0.1` and is not a security
boundary. Any other process running as the same user can use it as a relay to
hosts it allows. Keep the port local; do not expose it.

**Limitations.**

- QUIC must still be disabled (`--disable-quic`); UDP cannot traverse an HTTP
  proxy.
- The proxy is fail-closed: if it dies, Blitz has no network. Restart through
  the launcher.
- HTTPS is filtered by host only (no certificate MITM), so paths are not
  inspected.
- `watch_update.py` still relaunches with a PAC. Proxy mode skips that watcher;
  after a Blitz update, relaunch manually through `launch_noads.ps1
  -UseLocalProxy`.
- Synthetic loopback timing (20 blocked `CONNECT` attempts each):
  PAC-style dead port `127.0.0.1:10009` mean 2037 ms vs local proxy 403 mean
  3.9 ms. On this Windows host a closed loopback port returns
  `WSAECONNREFUSED` after about 2 seconds, so the dead-port column mostly
  measures that OS behaviour.

**Live A/B (2026-12-08, Blitz 3.0.36, 90 s per mode, cache cleared before
each, netlog analysed with `verify.py` logic):**

| Mode | Ad requests blocked | Ad succeeded | Blitz requests | Verdict |
|---|---:|---:|---:|---|
| PAC (dead proxy) | 3/3 | 0 | 448 | INCONCLUSIVE (ad_total < 5) |
| Local proxy | 3/3 | 0 | 519 | INCONCLUSIVE (ad_total < 5) |

Both modes blocked the same boot-time ad hosts (`cmp.inmobi.com`,
`dn0qt3r0xannq.cloudfront.net`, `live.primis.tech` — the last two also visible
as `BLOCK CONNECT` lines in the proxy log) and otherwise let Blitz traffic
through. On 3.0.36 the ad stack only fired 3 requests in 90 s, below
`verify.py`'s `MIN_AD = 5` PASS threshold, so neither mode claims PASS; the
meaningful result is 0 ad successes in both. Idle CPU was not measured (the
measurement harness mis-parsed the locale-formatted CPU counters); treat CPU
impact as unmeasured, not zero. A first attempt was discarded because Blitz
auto-updated 3.0.35 -> 3.0.36 during the PAC window.

### Keeping the PAC current after a Blitz update

Blitz updates itself in place. `scripts/sync_pac.py` reads the installed
`app.asar` version, compares it with `build\.state.json` and the hash of
`domains.txt`, and rebuilds the PAC only when one of them changed:

```powershell
python scripts\sync_pac.py            # regenerate if needed
python scripts\sync_pac.py --force    # always regenerate
```

The launcher drives everything; no background service or scheduled task is
installed:

1. **Before launch** `launch_noads.ps1` calls `sync_pac.py`, so a client that was
   updated since the last run gets a fresh PAC before Blitz starts.
2. **After launch** the launcher starts `scripts\watch_update.py` hidden with the
   current size of `%APPDATA%\Blitz\app.log`. The watcher tails that log for the
   updater verdict:
   - "Update ... is not available" - exits within seconds, nothing stays running.
   - update found - keeps watching the version in `app.asar`. Blitz usually
     quits so the installer can replace the app; the watcher keeps waiting while
     no Blitz process exists, then detects the new version, rebuilds the PAC,
     stops any Blitz process the installer relaunched without the argument, and
     starts Blitz again with the fresh `data:` PAC. One restart maximum, then it
     exits.
   - Blitz quits without updating - watcher exits.

   Because Blitz checks for updates hourly, the watcher then enters session
   watch (`--session`): it keeps polling the installed `app.asar` version for
   up to 8 hours. If a mid-session update relaunches Blitz **without** the PAC,
   only a freshly started process (younger than 10 minutes, so still at login)
   is rebuilt and restarted. An older, possibly in-game session is left alone
   and the next launcher click fixes it. The session watch logs its decision in
   `build\update-watch.log` and never installs a scheduled task. Pass
   `-NoSessionWatch` to keep the old short-lived watcher only.

   Activity is logged to `build\update-watch.log`. Pass `-NoWatch` to
   `launch_noads.ps1` to skip the update check for a single launch.

`build\sync.log` and `build\update-watch.log` rotate at 1 MB and keep three
backups (`.1` newest, `.3` oldest), so long-running installs do not accumulate
an unbounded log.

Note that syncing only re-encodes the domain list that is already checked in. It
does not discover new ad domains; add those to `domains.txt` and the next sync
picks them up.

### Auto-update check

Before the PAC sync, `launch_noads.ps1` runs `scripts\check_update.py`
against GitHub releases. When a newer release exists it prompts with the new
tag, the current version, the asset name, its size and host; only after the
user confirms does it download (https, github.com/githubusercontent.com
hosts only, size-checked) and run the downloaded Setup elevated with
`--silent`. Declining, or any check/download/install failure, is logged and
ignored — an update problem never blocks the Blitz launch. Pass
`-SkipUpdateCheck` to opt out for a launch; the check is also skipped when
dialogs are disabled.

### Cache clearing

Blitz keeps an HTTP cache, a code cache and a Service Worker cache under
`%APPDATA%\Blitz`. Cached ad creatives can render before the PAC blocks a
request, so the launcher moves those folders to a timestamped backup under
`%LOCALAPPDATA%\BlitzNoAds`. Clearing now happens once per Blitz version or
`domains.txt` change instead of on every launch: `sync_pac.py` writes
`build\.cache-clear` only when the version or domain digest changed (the first
sync also writes it), and `clear_cache.ps1` no-ops when that marker is absent.
A normal launch therefore leaves the caches in place and does not pay the move.

To time the difference, compare launches before and after a version or domain
change with the update watcher disabled so only the launch path is measured:

```powershell
Measure-Command { powershell -NoProfile -ExecutionPolicy Bypass -File scripts\launch_noads.ps1 -NoWatch }
```

### Diagnosing a launch

`scripts\diagnose.py` prints a plain-text report of the current install. It is
read-only, informational, and exits 0 even when parts cannot be determined:

```powershell
python scripts\diagnose.py
# override the paths used by the report
python scripts\diagnose.py --build-dir build --domains domains.txt
```

It covers the Blitz exe/asar and version, the PAC URL file and its age, the
state file and domain count, the running Blitz main process (pid, creation
time, whether `--proxy-pac-url` / `--proxy-server` is present), the wiring
state entry counts, the last five lines of `build\sync.log` and
`build\update-watch.log`, and the Python interpreter in use. For a live
shortcut/registry check it points at
`powershell -File scripts\retarget_shortcuts.ps1 -DryRun`.

The output never includes PAC contents, domain lists or netlog URLs, so it is
safe to paste into an issue. `build\verify-netlog.json` is different: it
contains the full request URLs (including query strings) from a verification
run. Do not paste that file into a public issue; share the `diagnose.py` output
instead.

### Discovering new ad domains

`scripts/discover_domains.py` reads the Blitz cookie database and the latest
netlog, finds hosts that are not covered by `domains.txt`, and prints them as
review candidates. It never edits `domains.txt` and never touches a running
Blitz: the cookie DB is copied to a temporary directory first.

```powershell
python scripts\discover_domains.py
# paste-ready lines for a human to review, not applied automatically:
python scripts\discover_domains.py --emit-domain-lines
# machine-readable report:
python scripts\discover_domains.py --json --out build\discover.json
```

The default inputs are `%APPDATA%\Blitz\Network\Cookies`,
`build\verify-netlog.json` (when present) and `domains.txt`. Add `--cookies`,
`--netlog`, `--domains` or `--allowlist` to override them.

An upstream corroboration flag is optional and fully offline. Download the
lists once, then pass them in; rules are read as `||host^` entries:

```powershell
curl.exe -L -o build\easylist.txt https://easylist.to/easylist/easylist.txt
curl.exe -L -o build\easyprivacy.txt https://easylist.to/easylist/easyprivacy.txt
python scripts\discover_domains.py --easylist build\easylist.txt --easyprivacy build\easyprivacy.txt
```

Output has three parts:

- **ADD-CANDIDATE** rows are corroborated by an upstream list, regardless of
  observation count. **REVIEW** rows are not in the upstream lists but were
  observed at least twice. **WEAK-REVIEW** rows were observed only once. Rows
  are grouped by registrable domain with cookie/netlog counts and an `upstream`
  yes/no flag. `--emit-domain-lines` prints
  `domain  # cookies:N upstream:yes/no` lines for manual review.
- **PRUNE-REVIEW** lists `domains.txt` entries whose registrable domain was not
  seen in either source. This is review material only; absence is not proof
  that a domain is dead.
- A summary of observed, listed and covered domain counts.

Blitz data partners and infrastructure (`blitz.gg`, `blitzapp.gg`, `iesdev.com`,
`championselect.net`, `microsoft.com`, `googleapis.com`, `gstatic.com`,
`windows.net`, `azureedge.net`) are allowlisted and never proposed for
blocking. Add more with `--allowlist FILE` (one suffix per line, `#` comments
allowed). Exit code is `0` when the scan completes, `2` when a source cannot be
read.


### System-wide hosts block (aggressive, affects everything)

```powershell
# elevated shell
powershell -ExecutionPolicy Bypass -File scripts\hosts_apply.ps1
# revert
powershell -ExecutionPolicy Bypass -File scripts\hosts_revert.ps1
```

The script writes entries between `# BEGIN BLITZ NOADS` / `# END BLITZ NOADS`
markers and backs up the hosts file to `%LOCALAPPDATA%\BlitzNoAds` before
touching it.

## Development / tests

The Python code is stdlib-only and lives as flat files under `scripts/`. Tests
are plain `unittest.TestCase` classes in `tests/` and run hermetically: temporary
directories, no network, and no real Blitz install. The PAC evaluation tests
skip themselves when Node is unavailable.

```powershell
python -m unittest discover -s tests -v
# optional, if pytest is installed
python -m pytest -q
```

CI (`.github/workflows/ci.yml`) runs on `windows-latest`:

- the unittest and pytest suites on Python 3.9 and 3.12,
- `tomllib` parse check of `pyproject.toml`,
- a PowerShell parser pass over every `scripts/*.ps1` plus PSScriptAnalyzer
  (`PSScriptAnalyzerSettings.psd1` at the repo root documents each excluded
  style rule),
- a PAC determinism check: generate `blitz-min.pac` twice and compare hashes.

`pyproject.toml` only declares project metadata and the optional `dev` extra
(`pytest`); nothing is built or packaged.

## Caveats

- Blitz ships its own DoH configuration to `chrome.cloudflare-dns.com`, so hosts
  file entries are respected only if the app falls back to the system resolver.
  In practice the block worked, but this can change between releases.
- Ad domains rotate. `domains.txt` is a snapshot, not a permanent list.
- Any client-side change breaks when Blitz updates the client or its ad stack.
- Blocking ads may conflict with Blitz's terms of service. The supported ad-free
  path is Blitz Premium. Use this on your own machine, at your own risk.
- `scripts/asar_inject.py` is included only because the analysis is documented
  there; do not expect it to produce a running app.

## License

Released under the MIT License; see [LICENSE](../LICENSE) for the full text.

The vendored Public Suffix List snapshot in `data/public_suffix_list.dat` is
distributed under MPL-2.0 (see [data/README.md](../data/README.md)); EasyList and
EasyPrivacy are not redistributed here - `scripts/discover_domains.py` only
reads local copies when you pass `--easylist` / `--easyprivacy`, and those
lists keep their own licenses.
