# SignPath signing setup (runbook)

Status: **not yet applied for**. The repository side is prepared
(code signing policy in `README.md`, per-exe version/company/product
metadata stamped by `scripts/build_installer.ps1` since #58). The
remaining steps need the maintainer's own SignPath.io account,
identity, and per-release approvals — they cannot be delegated.

## Why SignPath Foundation

Free Authenticode signing for open-source projects. The certificate is
issued to SignPath Foundation, so binaries show publisher
"SignPath Foundation"; the private key never leaves their HSM. Every
release needs a manual approval in the SignPath portal. Eligibility
conditions: <https://signpath.org/terms>.

## Maintainer steps (one time)

1. Enable two-factor authentication on the GitHub account (SignPath
   Foundation requires MFA on the source-code repository).
2. Create a SignPath.io account at <https://app.signpath.io> with your
   own e-mail/password and enable MFA there too. Never share these
   credentials or type them anywhere but signpath.io.
3. Create a project linked to `supposedtobescruz/blitz-adblock`.
4. Create one artifact configuration per binary (exact input syntax:
   current SignPath docs at
   <https://docs.signpath.io/documentation/artifact-configuration/reference>):
   - `BlitzNoAds-Setup-*.exe` — ProductName `Blitz No Ads`
   - `BlitzNoAds-Clean-*.exe` — ProductName `Blitz No Ads Clean`
   - `BlitzNoAds-Wrapper.exe` — ProductName `Blitz No Ads Wrapper`
   - CompanyName `BlitzNoAds` on all three; version attributes already
     match the release version by construction (#58).
5. Apply at <https://signpath.org/apply>. Ready-to-paste answers are in
   the next section. Acceptance is discretionary (reputation review);
   if declined for low reputation, reapply after visible traction
   (releases, users, stars) accumulates.
6. After approval, create an API token in the portal and store it as
   the `SIGNPATH_API_TOKEN` repository secret
   (`gh secret set SIGNPATH_API_TOKEN` — paste at the prompt, never in
   chat or files).

## Application answers (paste-ready)

- **Project:** blitz-adblock —
  <https://github.com/supposedtobescruz/blitz-adblock>
- **License:** MIT (OSI-approved, no dual licensing).
- **What it is:** A Windows tool that blocks the Blitz.gg desktop
  client's in-app advertising for the Blitz process only, using a
  process-scoped PAC file (default), an opt-in loopback proxy, or a
  hosts fallback. No resident daemon. Installer and cleaner are
  self-elevating exes with embedded payloads; source and build scripts
  are fully open and builds run in public GitHub Actions.
- **Maintenance:** Single maintainer, actively developed since
  2026-11-07 (108+ commits at application time), tagged releases
  v0.1.0/v0.1.1/v0.1.2 within the first month, CI green (Python
  3.9/3.12, PowerShell parsing + PSScriptAnalyzer, PAC determinism).
  Update the numbers at submission time.
- **Why signing:** Unsigned binaries trigger SmartScreen warnings and
  documented antivirus false positives (e.g. Microsoft
  `Trojan:Win32/Wacatac.B!ml` on Setup/Clean in VirusTotal reports).
  Users cannot verify publisher identity today.
- **Team/roles:** Single maintainer is committer, reviewer and
  approver; every signing request is personally approved in the
  SignPath portal before publishing (see "Code signing policy" in
  README.md).
- **Privacy/security:** No telemetry. Network access only on explicit
  user action (confirmed update check from GitHub releases;
  maintainer-run Public Suffix List refresh). Full uninstaller
  provided; installer announces every system change (shortcuts, Run
  value, IFEO) in its GUI/wizard before applying anything.

## Release workflow integration (after approval)

Signing must happen **before** `SHA256SUMS.txt` generation and the
VirusTotal submit, because signatures change the file hashes. Target
order in `.github/workflows/release.yml`: build unsigned → submit to
SignPath → approve in portal → download signed binaries → generate
SHA256SUMS → VirusTotal submit → create + publish release.

Draft step (verify current inputs against the action README at
<https://github.com/signpath/github-action-submit-signing-request>
before enabling):

```yaml
- name: Submit binaries to SignPath
  uses: signpath/github-action-submit-signing-request@v2
  with:
    api-token: ${{ secrets.SIGNPATH_API_TOKEN }}
    organization-id: <ORG_ID>
    project-slug: blitz-adblock
    artifact-configuration-slug: <CONFIG_SLUG>
    github-token: ${{ secrets.GITHUB_TOKEN }}
    wait-for-completion: true
    output-artifact-path: build/installer-signed
```

Operational notes:

- `wait-for-completion: true` blocks the job until approval; keep the
  job timeout comfortably above expected approval latency, or split
  submit/approve/download across workflow runs. Decide at integration
  time based on real approval turnaround.
- One artifact configuration per exe (see above) may require one
  submit step per configuration/slug.
- After wiring, cut a test release and verify: signatures present
  (`Get-AuthenticodeSignature`), SHA256SUMS matches the signed files,
  VirusTotal shows the signed hashes, `winget validate` inputs
  (hash) updated to the signed Setup hash.
- The standalone `clean`/`setup` exes users already downloaded stay
  unsigned; only new releases carry signatures. Keep publishing
  SHA256SUMS + VirusTotal links regardless (transparency).
