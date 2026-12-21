# New-duel natural wonder replacement

## Scope and pipeline

Core explicitly sets `duel_wonder_policy=true` only for NEW casual/tournament duels. Effective `mapParameters.noNaturalWonders=false` is required. Existing game/restart, FFA and wonders-off launches retain the legacy path; policy is not inferred from player count. `nochecks` skips quality thresholds only, never replacement/native validation.

Policy path:
1. Prepare exact selected official/custom engine and ruleset.
2. Copy them to private temporary staging; generate a native checkpoint before starting units/discoveries/effects.
3. Check ordinary map criteria without the obsolete El Dorado/Fountain rejection.
4. Process source wonders in the fixed documented order and coordinate order. Draw a FULL sequential weighted permutation without replacement, using actual effective ruleset weights, then exclude occupied types. Try candidates in that order. Each successful type becomes occupied.
5. Native shadow-map placement, candidate terrain predicates and neighbor/lake/river transformations. Reject physical changes to protected cities/units/start tiles/resources/improvements or another wonder tile; recheck terrain for replacements, not untouched permitted wonders. Exhaustion discards the whole map; no backtracking, deletion or relocation.
6. Recheck quality, resume exact native startup, native full-state roundtrip, and validate final placement/group/duplicates with ORIGINAL provenance and starting locations.
7. Only then call native authentication and `MultiplayerServer.uploadGame(withPreview=true)`. No staged save/preview is published.

Exact compiled engine/ruleset snapshot is also used for publication. SSH launchers snapshot their remote JAR/mods, then publish on the original SSH host from that same snapshot. Custom checksum is enforced with noupdate too. Bounded retries, per-phase deadlines and cancellation cleanup remain mandatory. Configuration/native compatibility errors fail once; unsuitable generated maps retry.

## JSON contract

`app/data/duel_wonder_replacements.json` has:
- `version: 1`;
- `replacements`: source name → ordered candidate-name array;
- `candidates`: requirements for exactly the referenced target wonders, not source constraints.

All seven sources are mandatory. Unknown names, duplicate keys/targets, missing/extra constraints, invalid values and empty mappings are fatal. Candidate array order is respected as the initial weighted-draw collection. Weights are NOT copied into JSON.

Each target contains `occursOn`, `turnsInto`, native `uniques`, `ownFaith`, `noResource`, and `groupSize`. Constraints are a strict declarative contract, NOT engine overrides: native rule fields must equal JSON before replacement, and native predicates/transformations execute those verified rules. A changed ruleset requiring different constraints fails explicitly rather than silently relaxing them. Eligibility considers terrain only: original `occursOn` and native terrain/neighbor uniques. There is NO minimum distance to any class of start/city and NO blanket distance between wonders; these are generator placement heuristics, not replacement terrain requirements. Duplicate types, valid group sizes/connected footprints, and protection from destructive changes remain mandatory. Exact start-tile collisions are protection against mutation, not proximity eligibility. Ordinary duel quality checks, including distances BETWEEN player starts, remain unchanged.

Untouched allowed wonders (including Great Barrier Reef and Krakatoa) are not blanket-revalidated for terrain, latitude, original provenance or generator spacing after city-state/start placement. Their names/footprints and physical tiles remain protected. Only replaced wonder cells undergo the placement terrain checks, before/after placement and after native finalization; source provenance is retained for these cells. Marine wonders remain outside both sources and candidate mappings.

Faith means the wonder's own intrinsic yield/effects, never civilization or pantheon bonuses. Unexpected own-Faith producers fail closed. Old Faithful is not rejected because of its name.

## Original terrain provenance

A singleton source `occursOn` proves its original top terrain, including sources with neighbor conversion. If a multi-option source demonstrably converted to Mountain, original terrain is unknown: ONLY its original `occursOn` test is skipped and logged. Current Mountain is not treated as original Mountain. Other candidate terrain predicates and the structural/collision safeguards remain enforced. Unknown non-Mountain provenance rejects the map.

## Spectator/barbarian startup

Start validation resolves Nation metadata from the effective Ruleset; serialized Civilization transient flags are not authoritative before initialization. Spectators and barbarians need no starting marker. Real civilizations and city states still require unique starts; unknown nations fail explicitly. Full transients, unit placement and visibility remain strictly after pristine checkpoint validation and replacement. After all startup phases, only spectator visibility is refreshed so native first contacts settle before the unchanged strict save roundtrip comparison. Final validation compares every wonder cell's physical state with the validated replacement checkpoint, without reapplying generator eligibility to untouched wonders.

## Private audit

Task.audit is never included in ordinary task/list/cancel serializers. Internal keyed `GET /tasks/{id}/admin-log` supplies cumulative audit; it fails closed even when generic dev API auth is disabled. Core separately persists events before game ID exists, with all failed attempts, then exposes only to admin AND nonparticipant (including merged/draft/live identities). Public errors contain no wonder names or coordinates. Core's full-backup script excludes private audit storage.

Audit records attempt/seed/staged game ID, exact engine/ruleset/policy digests, source+coordinates, full weighted order/weights, duplicate/placement reasons, unknown-terrain skip, native changes, exhaustion/restart and final validation.

## Tests and limitations

Unit suites cover gating/nochecks, strict JSON, weighted permutations, occupied types, cancellation, no early publication and private serializers. `DuelWonderTest` verifies native shadow/rollback, original terrain, neighbors/Gibraltar/lakes/rivers, proximity acceptance versus exact start/unit/city collision protection, untouched allowed wonders, multiple sources and final validation. Opt-in `tests/native/test_duel_publish_integration.py` runs exact JARs against a loopback HTTP sink with no production publication. Set `DUEL_TEST_JAR` and optional pipe-separated `DUEL_TEST_RULESETS`.

Native staging uses selected-engine private startup APIs, guarded by reflection and exact checkpoint identity. Incompatible future engines fail closed; they must be tested before claiming support. Browser rendering is not verified by these backend tests.
