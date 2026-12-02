# Exact-SHA production releases

All three repositories carry the same stdlib-only `scripts/deploy_release.py`
and safety tests; keep copies synchronized. Workflow differs only by service.
Push the complete restored baseline to main; the Actions checkout and archive
are the triggering SHA, never whatever `origin/main` happens to mean later.
The archive's Git PAX commit marker is checked on the host. No source tree reset,
manual rollout, `down`, orphan removal, image pruning or database migration occurs.

## Host prerequisites and preserved state

Existing DEPLOY_HOST/USER/KEY secrets, passwordless sudo, Python 3.10+, GNU timeout,
Docker Compose v2+ with JSON config, and existing named containers are required.
No host package/config installation is performed. A host-wide flock serializes
all repositories' build/activate/health transactions on the small host. Actions
concurrency avoids interrupting a deploy (do not manually cancel active deploys).

Read-only inspection on 2026-12-02 found per-service Compose directories beneath
`/var/docker/compose`, JSON emergency overrides pointing into
`/var/docker/releases/replay-20261201`, and unchanged Compose project names.
Game's override additionally contains REPLAY_CACHE_DIR and its persistent bind
mount: these MUST remain. Core localhost8087, game8085, web localhost8089, .env,
external networks, Unciv.jar, core-data mounts and upload proxy remain unchanged.
Web's existing nginx runtime proxy configuration comes from the restored image;
this script does not touch external reverse-proxy configuration or its caches.

Deploy saves protected (umask077) Git status, tracked diff, untracked inventory,
raw Compose/.env, running container inspect, fully resolved Compose and old image
ID to `/var/docker/releases/actions/SERVICE/SHA-TIMESTAMP` before mutations.
These records contain secrets: never upload them to Actions or print config.
Untracked source content remains in the untouched original checkout. This release
engine intentionally DOES NOT RESET production; no dirty/untracked file is lost.
Application-data backups must be arranged separately before schema migrations.

A resolved snapshot keeps existing runtime settings and absolute mount paths.
Only target build.context and image are changed, plus OCI revision build label.
The new image is `local/SERVICE:git-FULL_SHA`; retained image IDs are the immutable
rollback references. Build and config validation precede container replacement.
Only `up -d --no-build --no-deps SERVICE` is used. HTTP /health (web /), running
state, optional Docker health status and exact image ID must all pass.

Root JSON override retains updated managed Actions build.context/image/revision
pins; all other override keys are preserved. Recognized replay and Actions pins
are accepted, unknown pins fail closed. Thus ordinary root Compose resolves the
released image/source rather than historical dirty code (normal releases still
MUST use Actions). `/var/docker/releases/actions/SERVICE/active.json` atomically
records active compose.json, image ID and SHA. Subsequent releases resolve the
container's config_files label, validate runtime agreement with root Compose and
pointer, and reject drift before build. Operational changes need deliberate
reconciliation of root and active config, not silently adopting one side.
Root pins/config, running image and pointer are rolled back together on failure.
SUCCESS.json includes Actions run URL and run attempt, explicitly passed through
sudo from known workflow context. Protected `build.log` retains stdout/stderr;
CI prints its path but never its contents. Inventory files/logs can contain
secrets and must remain host-local and root-readable only.

The global lock wait is bounded to 300s (failure means retry the workflow), build
1500s plus 20s kill grace, Compose lifecycle commands 180s, and each health phase
180s. This leaves margin below SSH55m/job60m for rollback; schedule repositories
sequentially instead of relying on a long queue. SIGTERM/HUP during the critical
config/activation/pointer transaction raise into rollback; repeated signals are
ignored during recovery. SIGKILL/power loss cannot be handled. Build occurs before
any live mutation. No shell/stdout build transcript is emitted to Actions.

## Rollback and recovery

Failed recreation or health automatically recreates the old exact image from
`rollback.json` and verifies it, then fails the job. A build/config failure never
recreates a container. Config/pointer/write failure also restores override, pointer and old
image. If rollback fails the job is red; operator investigation is mandatory.
No algorithm can recover from host power loss or SIGKILL automatically; retained
rollback records remain usable. For emergency operator recovery (not normal
release), with the protected release path from Actions output:

```sh
sudo docker compose --project-directory /var/docker/compose/SERVICE \
  -p SERVICE -f /var/docker/releases/actions/SERVICE/SHA-TIMESTAMP/rollback.json \
  up -d --no-build --no-deps SERVICE
```

For manual disaster recovery also restore docker-compose.override.yml.before
and active.before.json (or remove the pointer if none existed), then verify root
Compose agreement, old image ID and local health. The baseline image and all mounts are
retained. Do not remove old images/release directories until rollback retention
is explicitly decided. Upload archives and release snapshots currently require
operator retention housekeeping; this script never prunes them.

## Integration gate

Restore production commits c16995a (core), ce89c2e (game), 1abf28c (web), including
all production-only functionality and native assets, atop latest remote main
before adding these ops-only commits. Never replace newly fetched remote commits.
Run application and cross-service contracts first. Deploy core, then game, then
web; wait for each healthy Actions completion. Per-repo concurrency/global lock
serialize resource use, not semantic dependency order. Avoid pushing overlapping
old/new revisions: GitHub does not guarantee queued workflow order.

Local health is necessary, not full product acceptance. Parent/operator must
verify authenticated replay, frontend assets and preserved feature endpoints
through the public entry point after all three workflows. No browser is started.

Tests: `python3 -m unittest discover -s scripts -p test_deploy_release.py -v`.
Unit tests cover preservation/idempotence/unknown pins, bounded lock wait, two
consecutive releases/root pins/drift, and config+pointer+image rollback on failed
health or SIGTERM, as well as failed recreation/build. They do not prove live rollout; release
must be monitored through Actions and post-release public checks.
