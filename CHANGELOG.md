# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Self-elevating `BlitzNoAds-Setup-<version>.exe` installer (embedded payload, `scripts/install.ps1`, uninstall entry, tag-driven release workflow).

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
