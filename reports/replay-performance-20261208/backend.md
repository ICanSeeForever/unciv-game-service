# Replay backend performance — 2026-12-08

## Scope and preflight

Read workspace AGENTS instructions supplied to the session; no additional AGENTS
found in this checkout. Only game-service changed. Existing ArtifactCache,
bounded I/O/native lanes, content identities and singleflight already solve the
required architecture; no external cache/library/service is warranted.
Reviewed docs/replay-artifacts.md, spectator state/build paths, artifact cache,
and internal game-summary freshness behavior. No browser, runtime changes,
core/frontend edits, push or deployment performed.
Baseline: 3d8f6585b09cb38bc4290cf4b8e933c92e76f521.

## Implemented

- Warm artifact reads return their own freshly decoded object directly instead
  of deep-copying that same full map again. Shared in-flight results still copy
  per waiter; no shared mutable personalized tree is introduced.
- Recheck singleflight after the asynchronous cache lookup. The existing second
  lookup inside preparation handles a preceding flight that completed meanwhile.
- Warm read has the existing replay_wait_seconds bound. Preparation receives the
  remaining deadline, not a fresh timeout. Cancellation/timeout does not release
  the underlying thread lane until that thread actually finishes.
- Scene preparation skips the unused second native-save deepcopy. Full/native
  normalization and original-save preservation remain unchanged.
- No identity/hash/rules invalidation changes, no TTL, no new API contract.

## Measurement

Reproducible script and raw JSON are adjacent to this report. Synthetic nested
4,000-tile artifact: 1,146,671 JSON bytes, 30 measured samples after warmup.
Old warm parse + deepcopy median: **78.56 ms**; new warm cache.get median:
**16.27 ms**, ~62.3 ms / 79% removed from this isolated stage.
The baseline explicitly reproduces old decompression/JSON decode + separate
lane deepcopy, not a previous complete HTTP request. This is NOT a production
S2G2 end-to-end benchmark or a claim that the reported .29 s request is now .016 s.
Archive decoding, save identity, revision hashing, personalization, JSON response
serialization, network and core ACL remain outside this microbenchmark.

## ACL and delta assessment

Internal game-summary deliberately performs a fresh authoritative save read and
fails closed for missing active rosters. Keep this invariant. Core's ~.6 s ACL is
outside this owned checkout; no authorization results are cached here. Per parent
coordination, ACL and delta are excluded from this release. In-flight-only roster
coalescing might help concurrent requests but does not reduce a single fresh read;
it needs separate cancellation, source-key, revocation and failure tests.

Scene and full still duplicate geometry. A possible future **additive**, coordinated
contract is part=native with required snapshotId AND scene artifactRevision guard,
returning only native overlays: civ-stat native fields, cities keyed by stable
owner+coordinates, tile yields keyed by coordinates, embarked unit markers keyed
by unambiguous unit identity. Response includes snapshotId, artifactRevision and
nativeStatus; mismatches return 409. It must retain fresh ACL and no-store, avoid
player IDs in shared deltas, and account for replaced construction/productionQueue,
city health/catalog/details and demographics, not only income/yields. Frontend
must merge only into the exact scene/request generation. A naive shallow patch
or coordinate-only unit identity is unsafe. This contract is a proposal only;
**no delta endpoint or frontend contract changes were implemented**.

## Verification

`PYTHONPATH=/tmp/replay-perf-backend-deps:$PWD REPLAY_CACHE_DIR='' python3 -S -m pytest -q`

**179 passed, 10 subtests passed**, 6 existing deprecation warnings. Added tests:
10 concurrent warm requests own independent nested trees; mutations/playerId
injection do not leak to other callers or later hits; warm hits never deepcopy;
timeout and cancellation of blocked reads retain lane capacity and start no build.
Existing singleflight, unavailable retry, corruption, restart, quota, authorization,
fresh names, snapshot guards and engine/rules invalidation tests also pass.

An initial broad run hit system pyOpenSSL versus temporary cryptography mismatch
(176 passed, one environment import failure). Running with -S and only isolated
service dependencies eliminates system site-packages; no source workaround or
system package changes were made.
