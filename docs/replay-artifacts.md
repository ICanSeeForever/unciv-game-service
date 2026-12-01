# Replay artifact pipeline (2026-12-01)

## Baseline and preserved fixes

Branch built from origin/main ec03a84d1c031e0503373636515febdcbebca40d.
Read-only SSH inspection confirmed the same production HEAD; tracked files clean,
with untracked accumulated_timeline, classic RekMOD and associated tests present.
Production mounts: /data/unciv rw, /data/core ro, /opt/unciv/Unciv.jar rw.
Original local dirty checkout was not modified. No deployment/push/browser used.

Selectively restored accumulated timeline route/service/tests, classic offline
RekMOD bundle (SOURCE.md pins upstream commit), live/installed/bundled ruleset
selection, whole-ruleset invalidation, and speed-remapping hotfixes. Launcher,
network, compose and unrelated local changes were not copied. Cold replay no longer
clones a mod from GitHub: install the intended rulesets before serving requests.
Existing FastAPI/asyncio/thread pool/files/gzip suffice; no Redis or worker service.

## Frontend/core contract (additive, legacy remains default)

* GET /spectator/games/{name}/state accepts existing turn/snap/rfile selectors.
* `part=scene` returns ordinary state geometry/save-backed fields, omitting native
  dependent values, with `nativeStatus: pending`. It never invokes Java.
* Omitted part or `part=full` retains the full legacy shape plus
  `nativeStatus: ready|unavailable`. Unavailable is not cached as success.
* Both return `snapshotId` (SHA-256 canonical original decoded save, BEFORE speed
  remapping/unboxing) and `artifactRevision` (scene schema; full engine fingerprint).
* Follow scene with full using SAME selectors AND `snapshotId=<scene.snapshotId>`.
  If selected content changed (Current, rotation replacement, idx movement), 409;
  reload scene. Never attach full to scene unless snapshotId matches and the UI
  request generation is still current. This is a full replacement, not a patch.
* Core must forward part/snapshotId and status 409. Default full keeps old core/UI
  functional if they do not yet support the additive contract.
* Metadata snapshots include snapshotId; detail includes manifestRevision. Preserve
  same turn/nation on different branches. idx and rfile remain mutable selectors,
  not immutable identifiers. snapshotId is a guard, NOT an independent lookup URL.
* Both state response types are private/no-store. Shared artifacts contain no
  player/playerId fields; current names and IDs are applied on each response after
  access checks. Core must still enforce ACL and strip playerId per existing policy.
* Completed Current uses the latest archived snapshot without external live fetch.
* Accumulated/deaths remain separate endpoints, never prerequisites for scene.

Direct inter-session send/steer tools were unavailable to this child. This document
is the contract for the parent to relay; it is not a claim of frontend/core signoff.

## Execution/cache

Two short-work threads and ONE native thread, each bounded by REPLAY_QUEUE_SIZE
(default 16); 503 + Retry-After on overload. Internal score/stats share native lane.
Singleflight keyed by save content + schema + selected JAR/wrapper/rules JSON content
+ scene/full. A cancelled/disconnected waiter cannot cancel a shared preparation.
REPLAY_WAIT_SECONDS (240) bounds waiting for an artifact; underlying thread is not
unsafely killed or its capacity released early. Native subprocess phases have
finite timeouts, including absolute daemon readiness/response deadlines.

Artifact RAM LRU stores compressed bytes (16 MiB default), disk quota 512 MiB with
oldest-access eviction, atomic replace, restart reuse, corruption recovery and
startup enforcement after quota reduction. Native result RAM LRU is independently
bounded to 8 MiB compressed bytes. Failed build tasks are removed and retryable.
All archive/cache/hash/build/state JSON serialization runs outside the event loop.
Content hashes deliberately do NOT rely on size/mtime: same-size rapid replacement
aliased timestamps in an acceptance test. This costs content reads on validation.

## Deployment requirements (not executed)

1. Integrate this commit with the other approved changes, not a dirty working tree.
2. Add a dedicated persistent volume/bind at `/data/replay-cache`, writable by the
   container UID. Set REPLAY_CACHE_DIR to that path. Empty string disables disk
   persistence; permission failures degrade to RAM/build, logged explicitly.
3. Set REPLAY_CACHE_DISK_BYTES / REPLAY_CACHE_MEMORY_BYTES / REPLAY_QUEUE_SIZE /
   REPLAY_WAIT_SECONDS as needed. Quotas apply to derived gzip artifacts only.
4. Keep ONE Uvicorn API worker/one owner per cache directory (no multiprocess file
   locking); do not multiply JVMs. Preserve production ports, proxies, networks,
   API key and existing ro/rw mounts. Compose deliberately unchanged here.
5. Keep correct JAR and intended mod JSON available; offline bundled classic/iron
   are fallbacks. Artifacts are versioned by actual loaded rules, not a promise of
   reconstructing historical upstream ruleset versions that were never retained.
6. Existing native-engine tmp snapshots are still ephemeral; install/persist exact
   live rules separately if retaining a nonbundled ruleset through redeploy matters.
7. Check /health, scene -> guarded full, accumulated, role/ACL masking through core,
   cache restart hit, and disk usage. Server-Timing currently reports total replay
   time. In-process cache counters/queue occupancy exist; phase metrics, request-ID
   correlation, loop-lag telemetry and production p95 measurements remain follow-up.

No production JVM/browser benchmark performed. The queue is a bounded first-step
thread executor, not a new process worker or priority/prefetch scheduler. An already
accepted preparation may finish after all viewers disconnect. Large initial
manifests hash/decode snapshots lazily on first request and keep only bounded ID
memoization; there is no eager whole-history scene/native precompute.

## Verification

`REPLAY_CACHE_DIR='' PYTHONPATH=/tmp/classic-game-test-deps:$PWD python3 -m pytest -q`

Coverage: deterministic encoding/content identity; 10-client singleflight; failure
retry; native-unavailable nonpersistence; cache restart; corruption and quota;
cancellation capacity accounting; responsive short lane during blocked native;
JAR/mod/schema invalidation; identity-neutral shared artifacts and fresh
personalization; scene avoids native; guarded full rejects changed snapshot;
offline completed Current; auth before cache; same-turn branch preservation;
ASGI status/headers/content length. Existing accumulated/trades/notifications/etc.
regressions are included.
