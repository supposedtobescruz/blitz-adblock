# Winget submission notes

Issue #62 deliverable (manifests + validation + MOTW investigation). The
actual pull request to `microsoft/winget-pkgs` is **not** opened yet: it
needs a fork / PAT decision, which is out of scope for this change. Issue
#62 stays open until that PR exists and its outcome is recorded here.

## Status

| Item | State |
|---|---|
| Multi-file manifest sets for 0.1.0–0.1.3 | Done, in `winget/manifests/` in this repo (each version's hash from its release asset digest, validate green; while PE builds are nondeterministic the pin must be refreshed from the published asset after each release — the release workflow warns on drift) |
| `winget validate` | Green (exact output below) |
| Installer SHA256 pinned and re-derived from a download | Matches |
| MOTW empirical test via `winget download` | **Blocked**: local-manifest downloads need an administrator-enabled winget feature on the test machine (evidence below) |
| Clean-VM SmartScreen test | Pending (no VM available in this environment) |
| PR to `microsoft/winget-pkgs` | Pending (fork/PAT decision) |

## Package identity

- **PackageId: `supposedtobescruz.BlitzNoAds`.** No earlier PackageId
  decision was found in `docs/av-friendly-roadmap-2026-12-09.md` (it only
  mentions winget as a roadmap item). The publisher part is the GitHub
  owner already used in the README release URLs and in the ARP
  `Publisher` value written by `scripts/install.ps1`. The package part
  `BlitzNoAds` matches the installer product and exe name prefix
  (`BlitzNoAds-Setup-0.1.0.exe`).
- **PackageName: `Blitz NoAds`** — matches the ARP `DisplayName` written
  by `scripts/install.ps1` and the installer assembly product name.
- **Manifest path:**
  `winget/manifests/s/supposedtobescruz/BlitzNoAds/0.1.0/` (publisher
  first letter lowercased, per winget-pkgs convention). This mirrors the
  destination path in a winget-pkgs fork.
- **PackageVersion: `0.1.0`** — the `v0.1.0` tag without the `v`; matches
  the setup version constant and the ARP `DisplayVersion` that
  `scripts/install.ps1` registers from `pyproject.toml`.

## Manifest files

| File | Purpose |
|---|---|
| `supposedtobescruz.BlitzNoAds.yaml` | Version manifest (`ManifestType: version`, `DefaultLocale: en-US`) |
| `supposedtobescruz.BlitzNoAds.installer.yaml` | Installer manifest (see decisions below) |
| `supposedtobescruz.BlitzNoAds.locale.en-US.yaml` | Default locale: publisher, URLs, MIT license, tags (`blitz`, `adblock`, `pac`, `windows`), moniker `blitznoads`, short/long description from the README summary |

All three use `ManifestVersion: 1.9.0` with `# yaml-language-server:
$schema=` header lines, and pass validation on winget v1.12.460
(output below).

### Installer decisions

- `InstallerType: exe` (generic), `Architecture: x64`, `Scope: user`
  (the payload installs under `%LOCALAPPDATA%\BlitzNoAds\app`),
  `MinimumOSVersion: 10.0.0.0`, `UpgradeBehavior: install`.
- Version-pinned URL and hash:
  `https://github.com/supposedtobescruz/blitz-adblock/releases/download/v0.1.0/BlitzNoAds-Setup-0.1.0.exe`
  with `InstallerSha256:
  27A3F0C717547573FD44936CE5B7E9D3FF9C95B14E3556450F897822B858AA0B`,
  taken from the `v0.1.0` release asset digest
  (`sha256:27a3f0c717547573fd44936ce5b7e9d3ff9c95b14e3556450f897822b858aa0b`).
- `ProductCode` is omitted: this is not an MSI. The HKCU uninstall key
  (`...Uninstall\BlitzNoAds`) has no MSI product code. Instead the
  installer manifest carries an `AppsAndFeaturesEntries` item with the
  exact ARP values `scripts/install.ps1` writes — `DisplayName: Blitz
  NoAds`, `Publisher: supposedtobescruz`, `DisplayVersion: 0.1.0` — and
  no `ProductCode` subfield.
- `ElevationRequirement: elevationRequired` on the installer: the
  Setup exe is built with a `requireAdministrator` application manifest
  (`scripts/build_installer.ps1`), so winget must elevate even though
  the payload scope is per-user. The elevation is needed for the
  machine-wide IFEO wiring; declining the UAC prompt fails the install.
- No `InstallerSwitches.Interactive` is declared, so a winget install
  always runs the unattended flow (silent defaults: desktop shortcut
  prompt defaults to yes, no launch prompt). Reviewers may revisit this
  if an interactive GUI path through winget is ever wanted.

### SilentWithProgress judgment

Both switches are set to `--silent`:

```yaml
InstallerSwitches:
  Silent: --silent
  SilentWithProgress: --silent
```

Reasoning: in the winget schema, `SilentWithProgress` is defined as
"the value that should be passed to the installer when user chooses a
non-interactive install" — i.e. winget runs the installer unattended
while winget itself shows progress. `BlitzNoAds-Setup-0.1.0.exe
--silent` is exactly that: it skips the GUI, all prompts and the
post-install launch dialog, runs the console backend (which prints log
lines that winget captures) and exits 0 on success. The setup GUI/progress
bar is not shown in this mode, but that progress is the installer's own;
the winget-level progress indication is unaffected. Omitting
`SilentWithProgress` was also tried: validation then succeeded only
with warnings (`Silent and SilentWithProgress switches are not
specified for InstallerType exe`) and a non-zero exit code, so it is
included with this justification recorded.

## Validation evidence

`winget --version`:

```text
v1.12.460
```

Command (run from the repo root, no credentials needed):

```powershell
winget validate --manifest winget\manifests\s\supposedtobescruz\BlitzNoAds\0.1.0
```

Final output, verbatim:

```text
Manifest validation succeeded.
```

Exit code 0. (A first attempt before adding the `# yaml-language-server:
$schema=` headers and `SilentWithProgress` ended with
`Manifest validation succeeded with warnings.` and exit code
-1978335192: three `Schema header not found` warnings plus the silent
switch warning quoted above. Both causes were fixed; the run above is
the clean re-run.)

## Hash re-derivation evidence

The pinned release asset was downloaded once to a temp directory
(download only; the installer was **not** run) and its SHA256
re-derived with `Get-FileHash -Algorithm SHA256`:

```text
27A3F0C717547573FD44936CE5B7E9D3FF9C95B14E3556450F897822B858AA0B
```

This equals the manifest `InstallerSha256` and the GitHub release
asset digest quoted above.

## MOTW empirical test — blocked, with fallback evidence

Question from issue #62: does a file obtained via `winget download`
carry a `Zone.Identifier` (MOTW) alternate data stream, and does
installing it on a clean VM trigger SmartScreen?

### winget download attempt (blocked)

The package is not published in any winget source yet, so `--id`
source lookup cannot work pre-merge. The equivalent local-manifest
form was attempted (download only, never `winget install`):

```powershell
winget download --manifest winget\manifests\s\supposedtobescruz\BlitzNoAds\0.1.0 --id supposedtobescruz.BlitzNoAds --version 0.1.0 -d %TEMP%\winget-motw-test
```

Decisive output lines, verbatim:

```text
This feature needs to be enabled by administrators. To enable it, run 'winget settings --enable LocalManifestFiles' as administrator.
```

Enabling it from the non-elevated shell used for this work:

```text
This command requires administrator privileges to execute.
```

So the winget-downloader MOTW check is **pending**: run it from an
elevated session (`winget settings --enable LocalManifestFiles`, then
the download command above, then
`Get-Item <downloaded exe> -Stream Zone.Identifier`), or after the
package merges, from any machine with
`winget download --id supposedtobescruz.BlitzNoAds --version 0.1.0 -d %TEMP%\winget-motw-test`.
The clean-VM SmartScreen install check is likewise still pending.

### Fallback download check (not a winget result)

As supporting evidence only, the same release asset downloaded
directly (not via the winget downloader) and inspected:

- Streams present: only `:$DATA` (439296 bytes).
- `Zone.Identifier`: **absent** on that file
  (`Get-Item -Stream Zone.Identifier` found no such stream).

Caveat: the direct-download tool does not stamp MOTW, so this says
nothing about what winget's downloader does. Do not generalize it; the
winget-specific check above remains the open item.

## Risks

- **Step 07 multi-AV PUA scan (from issue #62).** winget-pkgs
  validation scans submitted installers with multiple AV engines; a
  PUA/malware classification can reject a custom bootstrapper. Current
  VirusTotal state for the v0.1.0 Setup exe (see
  `docs/av-friendly-roadmap-2026-12-09.md`) is 8 detections including
  Microsoft `Trojan:Win32/Wacatac.B!ml` — unsigned exe + embedded
  compressed payload + PowerShell child + IFEO `Debugger` registration
  + `requireAdministrator` is precisely the flagged pattern. The
  embedded payload already in Setup/Clean lowers the risk relative to a
  downloader stub, but a rejection on this scan is likely until the
  signing (#57) and heuristic-surface (#60) work lands, or vendor
  false-positive submissions clear the current hashes. Submitting
  before then should be a deliberate decision, with the outcome
  documented either way.
- **Unsigned + `requireAdministrator`:** yellow UAC prompt, and
  SmartScreen reputation resets per hash — every rebuild starts at
  zero reputation until signing (#57) provides a stable publisher
  identity.
- **Unattended-by-default winget installs:** because no `Interactive`
  switch is declared, winget installs skip the GUI choices (desktop
  shortcut prompt defaults to yes, no launch prompt). Acceptable for
  winget's silent model, but it is a behavior reviewers should confirm.
- **Hash pin fragility:** any rebuild of the same version changes the
  SHA256 and breaks the manifest; per release, regenerate the URL/hash
  and re-run validation.
- **Local validate is not the PR pipeline:** a winget-pkgs PR adds URL
  reachability/hash re-checks, naming and policy bots, the AV/PUA scan
  above, and human review of publisher identity and tagging.

## Remaining steps for the actual winget-pkgs PR (pending)

1. Decide the fork account and PAT arrangement (not done; deliberately
   out of scope so far).
2. Fork `microsoft/winget-pkgs`; on a branch, copy the three manifests
   to `manifests/s/supposedtobescruz/BlitzNoAds/0.1.0/` in the fork
   (the repo-local `winget/manifests/` tree mirrors that path).
3. Re-run `winget validate --manifest <that directory>` on the fork
   copy and confirm `Manifest validation succeeded.`
4. Optionally, from an elevated session, run the blocked MOTW download
   check above and record the `Zone.Identifier` result in this file
   before submitting.
5. Open the PR with the conventional title
   `New package: supposedtobescruz.BlitzNoAds 0.1.0`, linking issue
   #62; expect the AV/PUA scan and bot checks described under Risks.
6. After merge: `winget download --id supposedtobescruz.BlitzNoAds`
   MOTW re-check plus a clean-VM install to observe SmartScreen
   behavior; record both results here.
7. Record the merge/rejection outcome (with rationale if rejected) in
   this file and close #62 only then.
