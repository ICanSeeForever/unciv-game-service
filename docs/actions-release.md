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

After success only the recognized emergency replay build.context/image fields
are removed from the original JSON override; all other keys are preserved.
Unknown override pins fail closed. Active release config is `compose.json` in
the printed release directory; SUCCESS.json records SHA/new/old images. Future
Actions deployments again snapshot live operational Compose files and choose
the new exact SHA. Plain `docker compose up --build` in the old checkout is NOT
a release method: it still contains historical sources. Use Actions exclusively.

## Rollback and recovery

Failed recreation or health automatically recreates the old exact image from
`rollback.json` and verifies it, then fails the job. A build/config failure never
recreates a container. Migration/write failure also restores override and old
image. If rollback fails the job is red; operator investigation is mandatory.
No algorithm can recover from host power loss or SIGKILL automatically; retained
rollback records remain usable. For emergency operator recovery (not normal
release), with the protected release path from Actions output:

```sh
sudo docker compose --project-directory /var/docker/compose/SERVICE \
  -p SERVICE -f /var/docker/releases/actions/SERVICE/SHA-TIMESTAMP/rollback.json \
  up -d --no-build --no-deps SERVICE
```

Then verify old image ID and local health. The baseline image and all mounts are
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
Unit tests cover preservation/idempotence/unknown pins and exact-image rollback
on failed recreate and failed health. They do not prove live rollout; release
must be monitored through Actions and post-release public checks.
