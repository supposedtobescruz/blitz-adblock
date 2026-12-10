# Contributing

Thanks for looking at blitz-adblock. The project is small and deliberately
conservative: it targets one application, keeps the runtime stdlib-only, and
prefers observed evidence over guesses.

## Development setup

1. Clone the repository:

   ```powershell
   git clone https://github.com/supposedtobescruz/blitz-adblock.git
   cd blitz-adblock
   ```

2. Install Python 3.9 or newer from https://www.python.org/downloads/. The `py`
   launcher is the most reliable entry point on Windows; a real `python.exe` on
   `PATH` works too. The Microsoft Store `python.exe` App Execution Alias is a
   stub and is rejected by the launcher.

3. Run the tests from the repository root:

   ```powershell
   py -3 -m unittest discover -s tests
   # or, if pytest is installed:
   py -3 -m pytest -q
   ```

   The suite is hermetic: temporary directories only, no network, and no real
   Blitz install.

4. If you change a PowerShell script, keep it parse-clean. CI parses every
   `scripts/*.ps1` and runs PSScriptAnalyzer with `PSScriptAnalyzerSettings.psd1`.
   A quick local check of one file:

   ```powershell
   $errors = $null
   [System.Management.Automation.Language.Parser]::ParseFile(
     "$PWD\scripts\launch_noads.ps1", [ref]$null, [ref]$errors) | Out-Null
   $errors
   ```

   An empty `$errors` list means the file parses.

## Adding domains

Domains live in `domains.txt`, one hostname per line. Blank lines and lines
starting with `#` are ignored by `scripts/make_pac.py`; inline comments are
**not** stripped, so never put a comment on the same line as a hostname.

1. Generate candidates from local Blitz data (read-only; the cookie database is
   copied first):

   ```powershell
   py -3 scripts\discover_domains.py
   # optional upstream corroboration, downloaded once:
   py -3 scripts\discover_domains.py --easylist build\easylist.txt --easyprivacy build\easyprivacy.txt
   # paste-ready lines for manual review:
   py -3 scripts\discover_domains.py --emit-domain-lines
   ```

2. Propose only `ADD-CANDIDATE` (corroborated upstream) or `REVIEW` (observed
   at least twice) rows, and include the observed evidence in the pull request.
   `WEAK-REVIEW` rows have a single observation and are not enough on their own.

3. Never add a public suffix. `make_pac.load_domains()` rejects entries such as
   `com.tr` or `cloudfront.net` with `ValueError: public suffix in domain
   list`. The PSL distinguishes ICANN and PRIVATE suffixes; both are refused.

4. Record provenance on its own comment line directly above the hostname,
   using the format printed by `--emit-domain-lines`:

   ```text
   # adrta.com  # cookies:12 upstream:no
   adrta.com
   ```

   The leading `#` makes the whole provenance line a comment, so the parser
   skips it. The hostname still needs its own plain line.

5. Respect the allowlist. Blitz data partners and infrastructure
   (`blitz.gg`, `blitzapp.gg`, `iesdev.com`, `championselect.net`,
   `microsoft.com`, `googleapis.com`, `gstatic.com`, `windows.net`,
   `azureedge.net`) are never proposed for blocking. `championselect.net` in
   particular is a Blitz data partner with many cookies; blocking it breaks
   the app. Add more via `--allowlist FILE` (one suffix per line) rather than
   hard-coding exceptions in a script.

## Changing scripts

- Keep the Python runtime stdlib-only. New third-party runtime dependencies
  are not accepted; `pytest` stays an optional dev extra.
- Add or update tests for behavior changes. Pure helpers should be callable
  without a real Blitz install.
- Bound every retry, wait, or network operation: a fixed attempt count and a
  timeout, like `scripts/update_psl.py` (three attempts, 30 s each). Long-lived
  loops need a hard cap.
- Do not launch Blitz, touch the registry, or use the network in tests or CI.
  Tests must stay hermetic and must not depend on a live client.
- Keep the PowerShell and Python PAC generators in sync; the parity test
  compares their output byte for byte.

## Building the installer

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1
# or, without the payload SHA256 manifest step:
powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1 -NoManifest
```

Output (`BlitzNoAds-Setup-<version>.exe`, `BlitzNoAds-Clean-<version>.exe`,
`BlitzNoAds-Wrapper.exe`) lands in `build\installer\`. The version comes from
`pyproject.toml`; CI's release workflow additionally asserts that the git tag
matches it. Never commit built binaries — releases are built from tags.

## Reporting security issues

Follow [SECURITY.md](SECURITY.md): report vulnerabilities privately via
GitHub Security Advisories, and never attach `build\verify-netlog.json`.

## Translations

The English `README.md` is the master document and the authoritative
version. Translations live beside it as `README.<code>.md` files:
`tr`, `de`, `es`, `pl`, `pt-BR`, `fr`, `ru`. The detailed manual
(`docs/README-DETAIL.md`) is English-only by design.

When adding or updating a translation:

- Keep the same structure and order as the master. Code blocks,
  commands, file paths, file names, and URLs stay byte-identical;
  only prose and headings are translated.
- Table-of-contents anchors must be regenerated from the translated
  headings (GitHub slugger: lowercase, spaces to hyphens, punctuation
  removed, unicode letters kept).
- Windows UI strings stay in English quotes (the UI language varies by
  install); a short localized gloss in parentheses on first use is fine.
- Every README file starts with the same language-switcher line, with
  its own language bold and unlinked. Adding a language means updating
  that line in every `README*.md` file.
- Each translation carries a note that it may lag behind the English
  master. When you change the master README's structure, update the
  translations in the same pull request when you can; a lagging
  translation with the note is acceptable, a restructured one without
  the note is not.

## Refreshing the Public Suffix List

The vendored snapshot is `data/public_suffix_list.dat` (MPL-2.0). Refresh it
with the bounded updater:

```powershell
py -3 scripts\update_psl.py
```

The script downloads up to three times with a 30 s timeout per attempt and
rewrites the snapshot atomically. After a refresh, update the snapshot date
and size notes in `data/README.md` and run the full test suite.
