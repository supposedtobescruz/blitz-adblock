# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Nothing yet.

## [0.1.3] - 2026-12-13

### Added

- Fluent GUI for `BlitzNoAds-Clean` (options/progress/done pages,
  cache-wipe option; `--no-gui` and `--silent` console contracts kept).
- README translations (Türkçe, Deutsch, Español, Polski,
  Português-BR, Français, Русский) with a language switcher.
- Release pipeline: test gate before publishing, dry-run smoke on the
  built exes, Wrapper included in SHA256SUMS/VirusTotal/release assets,
  changelog section auto-embedded into release notes, payload zip
  timestamp normalization.

### Fixed

- Clean no longer reports success after a failed uninstall: failures
  are recorded and the app tree/wiring state are kept for retry. The
  registered uninstaller now removes its own entry and the app tree.
- Setup discovers the Blitz install location (registry) and skips
  update protection with a clear warning when Blitz is not found;
  the previous install is kept until the new one is proven
  (rollback on failure).
- GUI install/clean can be cancelled (with child-process kill) and
  time out cleanly; concurrent Setup/Clean runs are refused via a
  single-instance mutex; partial failures are reported per step.
- Local proxy tunnels no longer die after 10 s idle and response
  relay is framing-aware; session watcher is single-instance and
  still watches after inconclusive boot verdicts; proxy mode keeps
  update protection after a Blitz self-update.
- Update checks back off after failures; update downloads verify
  the host (dot-boundary) and SHA256SUMS before elevated install.
- Hosts writes are atomic and refuse empty domain lists; backups
  are pruned.
- `verify.py` counts only proxy-refusal errors as blocked;
  `diagnose.py` output redacts username and URLs.
- PowerShell/Python PAC parity on overlapping PSL exception rules;
  the Python resolver requires >= 3.9 with a probe timeout.
- Wrapper hardlink refresh also triggers on write-time divergence
  (same-size rename-replaced updates).

## [0.1.2] - 2026-12-10

### Fixed

- Elevated-binary trust (#43): Clean runs the installed `uninstall.ps1` only
  when all three installed scripts hash-match its embedded copies; otherwise
  it extracts and runs the embedded copies from the app directory (never
  `%TEMP%`). Setup re-hashes every extracted `scripts\*` file against the
  payload manifest immediately before spawning `install.ps1` or the launcher
  and aborts visibly on any mismatch.
- Heuristic surface (#60): installer/product PowerShell spawns and created
  shortcut/Run arguments use `RemoteSigned` (plus `NonInteractive` on
  non-interactive spawns) instead of `Bypass`; install-location (per-user
  `%LOCALAPPDATA%`) and IFEO-in-`install.ps1` decisions are documented in
  `docs/av-friendly-roadmap-2026-12-09.md`.
- Wiring-state shortcut lookup resolves 8.3 short paths to their long form
  so entries seeded with short-form paths still match enumerated shortcuts.

## [0.1.1] - 2026-12-10

Patch release: installer identity stamping, launcher/watch/wiring fixes
(all-main-process selection, argument-preserving retarget, boot-window
verdict), winget manifests, and the post-0.1.0 hardening listed below.

### Added

- Self-elevating `BlitzNoAds-Setup-<version>.exe` installer (embedded payload,
  `scripts/install.ps1`, uninstall entry, tag-driven release workflow), with a
  Fluent GUI (brand rail, option cards, progress/done/error pages), console
  mode, `--silent` mode, and a `--no-gui` pass-through for scripted installs.
- IFEO update protection (#12 design): Blitz relaunches after self-update go
  through `BlitzNoAds-Wrapper.exe`, which spawns the real app via a
  `BlitzReal.exe` hardlink, so blocking survives Blitz updates without a
  resident daemon. Optional at install time; remembered across updates.
- Standalone `BlitzNoAds-Clean-<version>.exe`: embeds the uninstall scripts
  and still cleans wiring/shortcuts when the installed app folder is missing.
- Launcher auto-update check (#13): at launch the launcher offers a confirmed
  download of the newest release (asset name, size, and host shown before
  downloading) and runs it elevated/silent; `-SkipUpdateCheck` opts out.
- Payload integrity: `SHA256SUMS` manifest generated at build time and
  verified by Setup before extraction; verification fails closed on missing
  manifests, path variants, and unlisted entries.
- `scripts/install.ps1 -WhatIf` dry-run that reports every planned write
  without touching shortcuts, registry, or hosts.
- Release transparency: the release workflow asserts the git tag matches the
  `pyproject.toml` version and attaches a `SHA256SUMS.txt` asset for the
  installer binaries; a non-blocking VirusTotal scan runs on each published
  release when the `VT_API_KEY` secret is configured.
- Antivirus false-positive issue template, `SECURITY.md` (private
  vulnerability reporting), `CODE_OF_CONDUCT.md`, Dependabot for GitHub
  Actions, and `CODEOWNERS`.

### Fixed

- Process selection now considers every `Blitz.exe`/`BlitzReal.exe` main
  process (not just the oldest): if any instance runs without the PAC/proxy
  flags the launcher restarts all of them, and the kill/wait flow targets all
  mains. Shortcut/Run detection matches the exe leaf name exactly instead of
  a substring.
- Retarget/repair forward the original shortcut arguments to the launcher
  and preserve all remaining Run-value arguments verbatim (only the exe token
  is replaced); repair backfills earlier retargets that dropped them.
- Session watch applies the update verdict across the whole boot window, so
  an early "not available" chunk followed by a "found version" chunk in the
  same launch is still detected as an update.
- Installer security hardening: Clean removes the correct IFEO leaf key;
  Setup extraction is stage-swap (staging directory, backup/rollback,
  preferences preserved) instead of overwriting the running app in place;
  silent updates honor the desktop-shortcut and update-protection choices
  saved at GUI/console install time.
- Auto-update download validation: asset selection binds to the release tag,
  downloads are restricted to https GitHub hosts, the downloaded size is
  enforced, and the installed `version.txt` is checked against the update tag
  after install so a mismatched build cannot loop the update prompt.
- Wrapper robustness: liveness probe for the proxy port file, no-loop
  fallback when the real binary cannot be spawned, and atomic hardlink
  replacement so a failed wrapper run cannot leave a stale `BlitzReal.exe`.
- Proxy protocol hardening (opt-in mode): `Transfer-Encoding` together with
  `Content-Length` and duplicate `Host` headers are rejected, body forwarding
  has an absolute deadline against slow-drip clients, and IDN hostnames are
  IDNA-encoded before blocklist matching.
- Wiring state validation: wrongly-shaped `wiring-state.json` now aborts
  retarget/uninstall instead of silently resetting recorded originals, and
  the state lock file is no longer deleted on close (which raced waiters).
- Hosts scripts: UTF-16LE/BE hosts files are detected and round-tripped in
  their original encoding, and the DNS-flush decision compares resolved
  paths instead of raw strings.
- Core script fixes: diagnose/verify skip malformed state and URL entries
  instead of crashing, `update_psl.py` validates the downloaded list before
  replacing the vendored snapshot, and the PAC sync writes state only after
  the marker so a failed sync cannot mark itself current.

## [0.1.0] - 2026-12-08

First tagged snapshot of the research tooling. The PAC workflow is the
supported path; the local proxy is an opt-in prototype. No live Blitz A/B
comparison of the proxy has been run yet.

### Added

- `LICENSE` (MIT), GitHub issue templates, `CONTRIBUTING.md`, and this
  changelog (#10).
- `scripts/discover_domains.py`: read-only discovery from the Blitz cookie
  database and netlog, with `ADD-CANDIDATE` / `REVIEW` / `WEAK-REVIEW` tiers,
  a built-in allowlist, and optional offline EasyList/EasyPrivacy
  corroboration (#3).
- Vendored Public Suffix List snapshot under `data/` plus
  `scripts/update_psl.py` for a bounded refresh (#1).
- `scripts/diagnose.py`: paste-safe diagnostic report covering versions, PAC
  and state files, running process flags, and recent log lines (#9).
- 1 MB log rotation for `build\sync.log` and `build\update-watch.log` via
  `scripts/log_rotate.ps1` and `scripts/logutil.py`, plus visible fatal-error
  dialogs in the launcher (#9).
- `scripts/uninstall.ps1` and JSON shortcut/Run state
  (`build\wiring-state.json`) with restore, dry-run, and an audit trail (#8).
- Opt-in loopback filtering proxy (`scripts/local_proxy.py`) behind
  `launch_noads.ps1 -UseLocalProxy`, with fail-closed startup and
  `CONNECT`-line logging (#4).
- Conservative session watch in `watch_update.py` for mid-session updates,
  bounded to an 8-hour window with a 10-minute process-age guard (#11).
- Test suite (`unittest`, optional `pytest`), `pyproject.toml`, and a
  `windows-latest` CI workflow covering Python 3.9/3.12, PowerShell parsing and
  PSScriptAnalyzer, and PAC determinism (#5).

### Changed

- PAC generation is PSL-aware: listed hosts collapse to their registrable
  domain (eTLD+1), so public suffixes such as `com.tr` and private shared
  suffixes such as `cloudfront.net` are no longer over-blocked (#1).
- Python resolution now prefers the `py` launcher and rejects the Microsoft
  Store `python.exe` stub; the PowerShell PAC generator matches the Python
  output byte for byte (#6).
- Cache clearing is marker-driven (`build\.cache-clear`) instead of moving the
  caches on every launch (#7).
- Shortcuts, the Start Menu entry, taskbar pin, and the autostart Run value are
  routed through `launch_noads.ps1`, with `-DryRun` for inspection (#8).

### Fixed

- `verify.py` no longer reports PASS when no ad requests were observed. It now
  prints PASS/FAIL/INCONCLUSIVE and exits 3 for an inconclusive run (#2).
- Uninstall restores only wiring that still points at the launcher and skips
  entries changed manually in the meantime (#8).
- Launcher failures now raise a visible fatal-error dialog instead of failing
  silently in a hidden window (#9).
