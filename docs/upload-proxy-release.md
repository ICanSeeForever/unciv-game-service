# Upload proxy release (2026-12-02)

External Unciv GET/PUT transport order is Lithium, Helium, then the existing direct
fallback. Lithium uses source-IP authorization; Helium uses BasicAuth. Credentials
are not tracked: Actions reads the root-protected host secret
`/home/forclaude/.local/share/infra-secrets/unciv-upload-proxies.json` via the explicit
`--upload-proxies-file` deployment argument. The loader requires the ordered pair
Lithium (167.172.169.173:8888), Helium (31.56.85.170:25288), and percent-encodes
username/password before constructing the comma-separated environment value.

The deployer first verifies the old root/active/pointer invariant, preserves the
old snapshot, then changes only `UNCIV_UPLOAD_PROXY` in the candidate and root
override. Build/image pins move with the exact Actions commit. Root normalized
Compose must equal the candidate before activation. Failed activation restores
old override, pointer, image and environment. Snapshots and logs are host-protected;
never copy their raw environment into reports. Successful upload logs contain
only the transport index, never proxy URLs/userinfo.

Normal Compose operations use the persisted image/context pins. Future releases
must use the Actions deployer, not only pull source or rebuild the historical dirty
checkout. The old endpoints 89.125.90.69 and 185.223.93.39 are absent from the active
proxy value; protected pre-release rollback snapshots intentionally retain history.
Do not use a historical proxy snapshot as an operational fallback to retired hosts.

Acceptance: verify active SHA/image and `SUCCESS.json`, normalized root/candidate
identity, unchanged runtime except proxy value, and HTTPS GET to
`https://uncivserver.xyz/` via each configured proxy from the final container.
Public API smoke checks are read-only. No live game creation or PUT is performed.
Rollback artifacts are recorded in the release directory alongside `active.before.json`,
`docker-compose.override.yml.before` and `rollback.json`; failure recovery is handled
transactionally by Actions. Any later intentional rollback must reconcile all three
runtime/pin/pointer records, retain the authorized live proxy pair, and release through
Actions rather than invoking an isolated old-image recreation.
