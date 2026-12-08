# Vendored data

## public_suffix_list.dat

- Source: https://publicsuffix.org/list/public_suffix_list.dat
- Snapshot fetched: 2026-12-08
- License: Mozilla Public License 2.0 (MPL-2.0)
- Size: 350531 bytes, 17074 lines

`scripts/make_pac.py` uses this snapshot to compute registrable domains
(eTLD+1). Refresh it with:

```powershell
python scripts/update_psl.py
```

The updater is bounded to three attempts with a 30 second timeout per attempt.
