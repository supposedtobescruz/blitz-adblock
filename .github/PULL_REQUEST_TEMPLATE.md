## Summary

<!-- What changed and why. Link the issue it fixes, e.g. "Fixes #12". -->

## Testing

<!-- Paste the exact commands you ran and their result. -->

## Checklist

- [ ] Tests run locally: `py -3 -m unittest discover -s tests` (or `pytest -q`).
- [ ] PowerShell scripts still parse; PSScriptAnalyzer is clean if scripts changed.
- [ ] `domains.txt` changes include observed evidence and use the documented comment format.
- [ ] `CHANGELOG.md` updated under `[Unreleased]` for user-visible changes.
- [ ] No live Blitz launch, registry change, or network access was added to tests/CI.
- [ ] No live Blitz verification is claimed unless `scripts\verify.py` was actually run, and its result is reported accurately.
- [ ] No secrets, `build\verify-netlog.json`, or full request URLs are included.
