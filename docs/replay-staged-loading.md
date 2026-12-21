# Staged native replay

The existing spectator state endpoint accepts `part=scene|core|details|full`.
Default `full` is backward compatible. Scene is the unchanged Python projection.

Core returns the full scene plus exact native map/vision/unit/yield/main-screen
statistics, current construction/queue/buildings, growth/starvation, health and
defense, and majority religion. It sets `nativeStatus=ready`,
`detailsStatus=pending`. Details returns a **complete composed state**, not a
patch, with `detailsStatus=ready`. It includes productionCatalog,
specialistDetails, greatPeople, borderExpansion, religionDetails, techTurns and
ranking. UI must not interpret missing deferred values as zero/empty.

Both requests should pass scene `snapshotId` and `artifactRevision`; a mismatch
returns 409. Authorization and selector resolution happen before cache reads.
Nickname personalization remains outside cached artifacts. Historical conditional
validation still runs at the core-service ACL gate, after personalization;
current remains no-store.

## One load, two packets

Native input `__STAGED__\t<save path>` loads one GameInfo, emits `STATS_CORE=`
immediately, then computes and emits `STATS_DETAILS=` on the same instance.
No GameInfo handles survive the request, no independent detail load is launched.
Ordinary path input still emits the previous `STATS_JSON=` full result.

Python holds the daemon lock through both packets. It publishes the core artifact
before reading details, merges only this request's packets, and caches composed
native output for legacy callers. A staged failure never triggers an automatic
second native load/one-shot fallback. Explicit retry may start a new single-load
attempt; the previous core remains usable. A protocol/transport failure kills
the daemon before it can leak unread output into another request.

Staged jobs share the existing one-worker native lane, bounded admission,
byte-limited compressed artifact memory/disk cache, and revision invalidation.
The staged job count is capped by replay_queue_size. Client cancellation/timeouts
abandon only that wait, not shared work: the admitted worker finishes/drains
details, bounded by the existing daemon call timeout. Old-turn results are useful
cache entries but cannot replace the UI's current generation. Failed details
aren't persisted; completed flights/futures are removed. A cache-hit core needs
no native job; a subsequent details miss starts one bounded retry. Native cache
hits project core from the already complete output without any GameInfo load.

No queue/process/runtime settings, gameplay saves, turns, archives, financial
or user data are changed by this feature. Deployment remains exact-SHA GitHub
Actions; retain root Compose image/context pins and active release pointer.
