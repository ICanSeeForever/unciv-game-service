# Paired bot diagnostics (2026-12-06)

Additive API contract:

- GET games/{id}/map-check: `issues_en` is positionally paired with legacy
  Russian `issues`, including each nation's total/unique luxury counts.
- GET tasks and tasks/{id}: `log_en` pairs with `log`; `error_en` pairs with
  `error`. Existing keys/text remain unchanged.
- `Task.add_log(msg, en=None)` accepts existing single-argument callers,
  copying opaque text when no translation is supplied. `update_task(error=...)`
  also defaults error_en to the same opaque string (including clearing None).
- Names, ruleset names and exception contents are deliberately not translated.
  Clients select a language; this service does not infer a user's language.
- Task state remains in-memory, as before. No migration or real game start
  is needed to verify the contract.

## Baseline and release

Pre-edit local HEAD, upstream main and active production revision all matched
`924b909f911fa05ff65a12f2364c2b0a783d9a96`.
Prior running image:
`sha256:d558534315c54de0997363a5a2b2efb5c2c328aa514cdd06d059d9ce2b096f50`.
Original checkout inventory remains 9 dirty tracked files plus 41 untracked
files, all present and classified in full-baseline-recovery.md; all original
tracked tests remain in the release tree. This release only adds paired
diagnostics and tests; no previous feature is replaced.

Active Compose retains port 8085, civ_network and all four bind mounts:
civ_server, Unciv.jar, read-only core data and persistent replay-cache.
Actions deploy_release.py snapshots raw Compose/env, inspect, dirty inventory,
old image and active pointer before activation; no runtime configuration edits
are part of this change. Deploy by complete main commit/push only. See
actions-release.md for automatic rollback, protected SUCCESS.json receipt,
active.json and managed root image/context pins. A source pull alone does not
change those pins.

Verification: full application/release suite plus focused mocked setup,
retry, cancellation, opaque errors, per-nation luxury and HTTP response contract.
No real games are created.
