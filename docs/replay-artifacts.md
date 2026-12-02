# Replay artifact pipeline (2026-12-01)

> Full baseline restoration follow-up: [full-baseline-recovery.md](full-baseline-recovery.md).
> It supersedes the original selective-copy omissions below; replay behavior remains intact.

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
  remapping/unboxing) and `artifactRevision` (engine/rules fingerprint for both scene and full).
* Follow scene with full using SAME selectors AND `snapshotId=<scene.snapshotId>`.
  If selected content changed (Current, rotation replacement, idx movement), 409;
  reload scene. Never attach full to scene unless snapshotId matches and the UI
  request generation is still current. This is a full replacement, not a patch.
* Core must forward part/snapshotId and status 409. Default full keeps old core/UI
  functional if they do not yet support the additive contract.
* Metadata snapshots expose `archiveDigest: "sha256:<compressed-archive hash>"`;
  they currently omit optional `snapshotId`. Detail includes manifestRevision.
  archiveDigest is NOT canonical snapshotId and MUST NOT be sent as the full-state
  snapshotId guard. Obtain that guard from scene. Preserve same turn/nation on
  different branches. idx/rfile remain mutable selectors, not immutable IDs.
  snapshotId is a guard, NOT an independent lookup URL.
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
Rules/save content hashes never use stat-only memoization. A measured follow-up
caches only settled runtime JAR digests, keyed by device/inode/size/ctime/mtime;
files written within the last two seconds (or future timestamps) always rehash.
This avoids rapid same-size timestamp aliasing while eliminating repeated 56 MiB
JAR reads. Rules JSON, wrappers and archive bytes remain content-checked each time.
Ordinary in-place writes/utime or atomic replacement invalidate the JAR digest;
privileged filesystem snapshots that restore ctime/inode require process restart.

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

No workload executed on production and no browser benchmark performed. A local
real-JVM smoke using read-only copied production fixtures is recorded below. The queue is a bounded first-step
thread executor, not a new process worker or priority/prefetch scheduler. An already
accepted preparation may finish after all viewers disconnect. Large initial
manifests stream-hash compressed archive bytes without decoding saves or building
canonical identities. No canonical-ID memo is required; there is no eager
whole-history scene/native precompute.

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


## Integration follow-up / release findings

Follow-up changes:

- Scene now uses the same content-based engine/rules artifactRevision as full;
  changing rules produces a new scene artifact even with unchanged snapshotId.
- Corrupt-cache unlink and failed atomic-write temporary cleanup cannot propagate
  permission errors. Malformed gzip deflate errors also degrade to recomputation.
- `/internal/game-summary/{name}` never reads the informational external TTL cache.
  It resolves fresh game_params UUID/host (not a potentially old archive UUID),
  reads a fresh save, sends private/no-store, returns 503 when an active roster
  cannot be obtained, and 404 for unknown lifecycle. A known ended game may still
  return the minimal informational summary. Core MUST fail closed on 503/404;
  do not convert either into an empty roster or reuse an earlier permission.
  Global informational active-summary behavior/TTL was deliberately retained.

### Local production-like smoke (2026-12-01, no deployment)

Read-only SSH copied `IronLeague-S2G2/106_Bulgaria_2026-11-26_13-09-10.tar.gz`,
production Unciv.jar (56 MiB), installed rules and compiled native wrappers.
Sensitive save itself is NOT in Git. Smoke script/results are under
`/tmp/replay-smoke-s2g2/`. Local runtime: Temurin Java 21 JRE; the host Java 17
cannot load production class version 65, and the copied production Java 21 binary
requires newer glibc. No packages/system configuration were changed. Compiled
wrappers/resources were supplied from production; javac cold compilation is NOT
included in the native-cold timing. Created native daemon was stopped in finally.

Snapshot: turn 106, 1925 tiles. Actual native result: ready, 24 civilization income
entries, 61 cities with native strength, 1058 tiles with realYield. Scene omitted
income/ranking, city growthTurns/strength and realYield, with status pending. Full
kept the same canonical snapshotId; changed snapshot returned 409.

| Measurement | Local elapsed |
| --- | ---: |
| Archive read + decode | 24 ms |
| Revision, forced JAR digest miss, median of 12 | 128.5 ms |
| Revision first application-cache miss | 129.3 ms |
| Revision warm, median / max of 11 | 5.49 / 5.70 ms |
| Scene, empty artifact cache | 341 ms |
| Scene, warm artifact cache | 143 ms |
| Full, empty cache + cold JVM (precompiled wrappers) | 2471 ms |
| Full, warm artifact cache | 150 ms |

Cache counters: two misses/two hits. No OS page-cache flushing was attempted;
these are local single-run timings, NOT production/network/browser p95 targets.
Re-run through the integrated core to validate query forwarding, ACL errors and
masking; frontend scene/full integration is outside this backend checkout.

Final regression run: 83 passed and 3 subtests passed (one existing Pydantic config
deprecation warning). Includes scene-rules invalidation, denied corruption cleanup,
denied replace+temporary unlink, settled JAR replacement, fresh ACL read failure,
and restored live participant after rollback.


## Cold-manifest follow-up (2026-12-01)

Production feedback: first S2G2 metadata was 7.028 s (warm 0.103 s) because the
initial implementation decoded/canonicalized all 124 saves to construct IDs.
That work is removed from metadata. Each compressed archive is hashed in 1 MiB
chunks on the existing bounded short-work lane; memory does not grow with save
payload sizes and no decoded-save cache/precompute or background task is added.
Canonical snapshotId is still computed on scene/full selection and remains the
authoritative guard. The frontend does not consume metadata snapshotId.

Duplicate semantics are deliberately conservative: backup entries byte-identical
to a rotation archive are omitted in favor of rotation, as before. Same-turn
branches with different archive content remain. Two repackaged archives of the
same logical save may now both appear; identifying their semantic equality would
require the expensive inflation this change removes. Never deduplicate on
turn/nation, filename, mtime or idx. archiveDigest changes on byte replacement,
even with preserved size/mtime, and consequently changes manifestRevision.
An exact copied archive keeps its digest. Metadata does not claim that
archiveDigest and snapshotId have interchangeable meanings.

Legacy current-UUID discovery now iterates tar headers and stops at the first
save entry instead of getmembers() scanning the complete archive. Normal
current-pointer resolution from game_params is unchanged.

### Full real-S2G2 metadata benchmark

Read-only SSH copied all 124 production archives (11,746,024 compressed bytes).
No production code/config changes or load test. Local first ASGI request, new
Python process, no application manifest/cache warmup:

| Measurement | Elapsed |
| --- | ---: |
| First actual ASGI GET /spectator/games/IronLeague-S2G2 | **34.93 ms** |
| New direct metadata handler | 31.58 ms |
| Warm handler median / max, 10 samples | 30.63 / 34.61 ms |
| Previous cold algorithm on identical fixture/machine | 4303.35 ms |
| Save decodes, new / previous | **0 / 124** |

No OS page-cache flushing was attempted; not a production/network p95 claim.
All 124 entries returned. Benchmark runner/results:
`/tmp/replay-smoke-s2g2/manifest_smoke.py`, `manifest-results.json`.
Fixtures contain private saves and remain outside Git. Existing scene/full
contract is unchanged; frontend/core need no new query parameters.

Regression result: **85 passed, 3 subtests passed**. Added explicit no-decode
manifest assertions, exact-copy dedup/repacked retention, same-turn branch
preservation, and manifestRevision invalidation with preserved mtime/size.
