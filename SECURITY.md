# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub's private
vulnerability reporting:

<https://github.com/supposedtobescruz/blitz-adblock/security/advisories/new>

Maintainers will review the report, reproduce it where possible, and
coordinate a fix before any public disclosure. This is a small
single-maintainer project, so response times are best-effort; there is
no bug bounty program.

Do **not** open a public issue for a vulnerability, and do not attach
`build\verify-netlog.json` or full request URLs to any report: the
netlog contains complete URLs, including query strings and
third-party identifiers. Describe the affected component (launcher,
installer, wrapper, proxy, PAC generation) and the steps needed to
reproduce instead. `python scripts\diagnose.py` output is safe to
share.

## Supported versions

Only the latest tagged release receives security fixes. Older tags
are snapshots; upgrade to the newest release (or build from `main`)
if you hit a security-relevant bug.

## Scope notes for reporters

- The opt-in local proxy binds to `127.0.0.1` only and is explicitly
  **not** a security boundary against other same-user processes; see
  the threat model in `docs/README-DETAIL.md`. Reports that only
  demonstrate same-user access to the loopback proxy are out of scope.
- Reports of antivirus/SmartScreen detections belong in the
  "Antivirus / SmartScreen false positive" issue template, not in
  private vulnerability reports, unless you also have evidence of
  malicious behavior.
- Setup/Clean/Wrapper binaries are currently unsigned. A detection
  with no other evidence of compromise is treated as a false
  positive until shown otherwise.
