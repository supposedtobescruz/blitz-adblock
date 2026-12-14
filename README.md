**English** | [Türkçe](README.tr.md) | [Deutsch](README.de.md) | [Español](README.es.md) | [Polski](README.pl.md) | [Português (BR)](README.pt-BR.md) | [Français](README.fr.md) | [Русский](README.ru.md)

# blitz-adblock

<p align="center"><img src="assets/candidates/banner-3-shield-only.png" width="920" alt="blitz-adblock banner: red shield with imNOTpayingUbro text and a wilted rose over a blurred Blitz bolt"></p>

<p align="center"><b>Block the in-app advertising stack of the Blitz.gg desktop client on Windows — scoped to Blitz only, with no system-wide DNS or hosts changes required for the default PAC approach.</b></p>

<p align="center">
<a href="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml"><img src="https://github.com/supposedtobescruz/blitz-adblock/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
<a href="https://github.com/supposedtobescruz/blitz-adblock/releases"><img src="https://img.shields.io/github/v/release/supposedtobescruz/blitz-adblock" alt="Latest release"></a>
</p>

> Research notes and tooling, not a fork of Blitz. This project is not
> affiliated with Blitz.gg; the Blitz name and trademarks belong to their
> owner, and the logo/favicon shown here are used only for identification
> (see [assets/NOTICE.md](assets/NOTICE.md)). The default path passes a
> `data:` PAC URL to this Blitz process only; everything else on the system is
> unaffected. The full manual is in [docs/README-DETAIL.md](docs/README-DETAIL.md).

**Contents:** [Why](#why) · [Features](#features) · [Quick start](#quick-start) ·
[How it works](#how-it-works) · [Verify and diagnose](#verify-and-diagnose) ·
[Modes](#modes) · [Caveats](#caveats) · [Docs](#docs) · [Security](#security) ·
[Code signing policy](#code-signing-policy) · [License](#license)

## Why

The motivation is performance, not philosophy. While Blitz idles in the
background it keeps the Aditude / Kueez / Primis / Google Ad Manager stack
alive, spawning dozens of bid requests and cookie-sync pixels per minute.
On a machine that is also running a game, that shows up as background CPU
load and frame-time spikes. This project targets that Blitz traffic only.

## Features

- **Blitz-scoped PAC (default).** A generated PAC routes listed ad hosts to
  `127.0.0.1:10009`, a port nothing listens on, so those requests fail fast.
- **Auto PAC sync after Blitz updates.** The launcher regenerates the PAC when
  the installed Blitz version or the domain list changes, including an
  update watcher that restarts Blitz once with the fresh PAC.
- **Opt-in local proxy mode.** `-UseLocalProxy` routes Blitz through a small
  loopback filtering proxy that can log blocked `CONNECT` hosts; fail-closed.
- **Installer exes.** `BlitzNoAds-Setup-<version>.exe` (Fluent GUI or
  `--silent`) installs and patches the wiring; `BlitzNoAds-Clean-<version>.exe`
  removes the install, wiring and shortcuts even when the app folder is gone
  (Fluent GUI by default; `--no-gui` and `--silent` console modes kept).
- **Update protection.** Setup registers an IFEO redirect (on by default) so
  Blitz relaunching itself after an update still lands in the wrapper and
  keeps blocking, with no manual re-retargeting. The wrapper spawns the real
  `BlitzReal.exe` hardlink next to the installed app.
- **Auto-update check.** The launcher checks GitHub releases and offers a
  confirmed, size/host-shown download + elevated silent install at launch
  (`-SkipUpdateCheck` opts out); the installer choice (desktop shortcut,
  update protection) is remembered across silent updates.
- **Shortcut/autostart wiring.** Existing Blitz icons and the autostart `Run`
  value are routed through the launcher, with first-seen originals recorded
  so they can be restored.
- **Verify and diagnose.** `verify.py` measures blocked vs. successful ad
  requests; `diagnose.py` prints a paste-safe report (no PAC contents, domain
  lists or netlog URLs).
- **Uninstall/restore.** Restores only wiring that still points at the
  launcher, and skips anything changed manually in the meantime.

## Quick start

### Prerequisites

- Windows 10 or 11, PowerShell 5.1 or newer (the bundled one is fine).
- Blitz installed at the default per-user path
  (`%LOCALAPPDATA%\Programs\Blitz\Blitz.exe`), or pass `-Exe` to
  `launch_noads.ps1` for a different location.
- Python 3.9 or newer for the default PAC workflow (`make_pac.py`,
  `sync_pac.py`, `watch_update.py`, `verify.py`), from
  https://www.python.org/downloads/. The `py` launcher and a real
  `python.exe` on `PATH` are detected; the Microsoft Store `python.exe`
  App Execution Alias is a stub and is **rejected** — install the python.org
  build and, if needed, turn the alias off under Settings > Apps > Advanced
  app settings > App execution aliases. No Python? `scripts\make_pac.ps1`
  writes byte-identical PAC files.

### Installer (recommended)

1. Download the latest `BlitzNoAds-Setup-<version>.exe` from the
   [Releases](https://github.com/supposedtobescruz/blitz-adblock/releases)
   page and double-click it. (`BlitzNoAdsWrapper.exe` among the release
   assets is the same wrapper Setup installs automatically — there is
   no need to download it separately.) Accept the UAC prompt — the installer
   elevates to write the shortcut wiring. Verify the download against
   `SHA256SUMS.txt` on the release page when one is published.
2. The exe is unsigned, so SmartScreen may show "Windows protected your PC".
   Choose **More info > Run anyway** only if you built it yourself or trust
   the release source. Antivirus detections on release binaries: use the
   false-positive issue template so the exact hash and detection name are
   tracked. Current release binaries were submitted to VirusTotal before
   publishing and can be queried by SHA256 there:
   [Setup 0.1.2](https://www.virustotal.com/gui/file/833a99511be8f67af799ec405aceac4930cfa56f4d292c77473d5b6bddaf82a5) ·
   [Clean 0.1.2](https://www.virustotal.com/gui/file/55fd0a52fdfd69df0c62e24d38984e34fdecb656b684e352fe7102a4f82e9d23).
3. It extracts the bundled app to `%LOCALAPPDATA%\BlitzNoAds\app` (no
   system-wide files), generates the PAC, retargets the existing Blitz
   shortcuts and the autostart `Run` value through `launch_noads.ps1`, and
   creates a `Blitz (no ads)` desktop shortcut. Launch Blitz through that
   shortcut or any retargeted icon.

An uninstall entry is registered under
`HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\BlitzNoAds`, so
**Settings > Apps > Installed apps > Blitz NoAds > Uninstall** restores the
original wiring via `scripts\uninstall.ps1` (the app folder can then be
deleted manually). `BlitzNoAds-Clean-<version>.exe` removes the install, wiring
and shortcuts. To build the installer locally instead, run
`powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1`;
output lands in `build\installer\`.

### Manual path (3 steps)

1. **Generate the PAC** from the domain list (hundreds of observed ad, SSP
   and tracker domains in `domains.txt`):

   ```powershell
   python scripts\make_pac.py
   ```

   Output goes to `build\`: `blitz.pac` (readable), `blitz-min.pac` (compact
   regex) and `blitz-pac-url.txt` (percent-encoded `data:` URL, ~6.1k
   characters). Without Python, `powershell -ExecutionPolicy Bypass -File
   scripts\make_pac.ps1` produces byte-identical files.

2. **Create the launcher shortcut**, which runs `scripts\launch_noads.ps1`
   hidden and passes `--proxy-pac-url="<data URL>" --disable-quic` to
   `Blitz.exe` (the PAC URL is read at launch time; QUIC is disabled because
   UDP cannot traverse an HTTP proxy and would bypass the PAC):

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\make_shortcut.ps1
   ```

3. **Route every other Blitz icon through the launcher** — desktop shortcut,
   Start Menu entry, taskbar pin and the `HKCU\...\Run` autostart value:

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\retarget_shortcuts.ps1
   ```

   Without this, launching from an untouched icon (or at login) starts Blitz
   without the PAC, which is how ads come back after an update.

If Blitz is already running without the PAC (or with an older one), the
launcher restarts it once so the block applies.

## How it works

| Step | What happens |
|---|---|
| Launcher | `launch_noads.ps1` syncs the PAC first, then starts Blitz with `--proxy-pac-url="<data URL>" --disable-quic` |
| PAC | Listed ad hosts are routed to the dead proxy `127.0.0.1:10009` and fail fast; other Blitz traffic goes through normally |
| Proxy mode (opt-in) | `launch_noads.ps1 -UseLocalProxy` starts a loopback proxy and launches Blitz with `--proxy-server=127.0.0.1:<port> --disable-quic` instead |

A `file://` PAC URL is ignored by this Chromium build (the PAC fetcher runs
in the network sandbox), which is why the PAC is passed as a `data:` URL.
The PAC path is **best effort**: the full end-to-end proof (every ad request
failing, Blitz fully functional) was not reproduced cleanly in netlog.

## Verify and diagnose

```powershell
python scripts\verify.py     # launches Blitz, reports blocked vs. successful ad requests
python scripts\diagnose.py   # paste-safe report: versions, PAC age, process flags, recent log lines
```

A `verify.py` PASS needs at least 5 ad requests with every one blocked and a
working Blitz CDN path; fewer ad requests print INCONCLUSIVE (exit code 3)
instead of a false PASS. DNS still resolves under the PAC (the PAC decides,
not DNS), e.g. `Resolve-DnsName securepubads.g.doubleclick.net`. Do not paste
`build\verify-netlog.json` into a public issue — it contains full request
URLs; share the `diagnose.py` output instead.

## Modes

| Mode | Scope | One-liner |
|---|---|---|
| PAC (default) | Blitz process only | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1` |
| Local proxy (opt-in) | Blitz process only | `powershell -ExecutionPolicy Bypass -File scripts\launch_noads.ps1 -UseLocalProxy` |
| Hosts (aggressive) | **System-wide, every app** | Elevated `scripts\hosts_apply.ps1` / `scripts\hosts_revert.ps1` |

The hosts block is verifiably effective (ad requests fail with
`net_error -105`) but it also blocks those domains for your browser and
every other app. The local proxy binds only to `127.0.0.1`, is not a
security boundary (any same-user process can use it as a relay), and is
fail-closed: if it dies, Blitz has no network. Details, threat model,
limitations and live A/B results are in the detailed manual.

## Caveats

- Ad domains rotate. `domains.txt` is a snapshot (hundreds of domains), not
  a permanent list; syncing only re-encodes the checked-in list.
- Any client-side change breaks when Blitz updates the client or its ad
  stack. Watch windows: mid-session updates are handled only within the
  watcher/session-watch limits described in the detailed manual.
- Blitz ships its own DoH configuration, so hosts entries are respected only
  if the app falls back to the system resolver — it worked in practice, but
  this can change between releases.
- Blocking ads may conflict with Blitz's terms of service. The supported
  ad-free path is Blitz Premium. Use this on your own machine, at your
  own risk.
- Patching `app.asar` does not work (the app exits with `E6 Error.`), and
  `scripts/asar_inject.py` is kept only as documented, rejected research.

## Docs

- [docs/README-DETAIL.md](docs/README-DETAIL.md) — detailed manual: full PAC
  usage, keeping the PAC current, proxy mode (threat model, limitations,
  live A/B), hosts mode, complete scripts table, verify/diagnose/uninstall
  details, cache clearing, domain discovery, development/tests, full caveats.
- [docs/findings.md](docs/findings.md) — how the analysis was done, what was
  measured, what failed and why.
- [docs/roadmap-post-v0.1.0.md](docs/roadmap-post-v0.1.0.md) — post-v0.1.0
  research/design notes.
- [docs/av-friendly-roadmap-2026-12-09.md](docs/av-friendly-roadmap-2026-12-09.md)
  — antivirus/SmartScreen reduction roadmap (signing decision, release
  transparency, VirusTotal results).
- [docs/winget.md](docs/winget.md) — winget submission notes: manifest
  decisions, validation evidence, MOTW test status, PR checklist.
- [CHANGELOG.md](CHANGELOG.md) · [CONTRIBUTING.md](CONTRIBUTING.md) ·
  [SECURITY.md](SECURITY.md)

Development: stdlib-only Python under `scripts/`, hermetic `unittest` tests
in `tests/` (`python -m unittest discover -s tests -v`); CI runs on
`windows-latest`. See the detailed manual for the full list.

## Security

Report vulnerabilities privately via GitHub Security Advisories — see
[SECURITY.md](SECURITY.md). Never paste `build\verify-netlog.json` or full
request URLs into a public issue; share `diagnose.py` output instead.

## Code signing policy

Signing is being set up and is not active yet: the submitted-for-signing
pipeline will submit release binaries (`BlitzNoAds-Setup`,
`BlitzNoAds-Clean`, `BlitzNoAdsWrapper`) for code signing before publishing
once it is active, and until then builds are unsigned. Unsigned builds are
verified via the SHA256 hashes published in `SHA256SUMS.txt` and on
VirusTotal. The signing application is in progress; see
[docs/signpath-setup.md](docs/signpath-setup.md) for the setup. The policy
below is the policy that will govern signing once it is active.

Free code signing provided by [SignPath.io](https://about.signpath.io),
certificate by [SignPath Foundation](https://signpath.org).

- Maintainer (committer, reviewer and approver): single-maintainer
  project — [supposedtobescruz](https://github.com/supposedtobescruz)
  reviews all changes and personally approves every signing request in
  the SignPath portal before signed binaries are published.
- Privacy: This program will not transfer any information to other
  networked systems unless specifically requested by the user or the
  person installing or operating it. The two user-initiated network
  operations are the launcher's update check/download from GitHub
  releases (only after the user confirms the prompt) and the
  maintainer-only Public Suffix List refresh from publicsuffix.org.

## License

Released under the MIT License; see [LICENSE](LICENSE) for the full text.
The vendored Public Suffix List snapshot is distributed under MPL-2.0
(see [data/README.md](data/README.md)). Third-party image assets and
trademarks are not covered by the MIT License; see
[assets/NOTICE.md](assets/NOTICE.md).
