# Native replay sight

`civStats[civ].visibleTiles` is the authoritative current tile mask (`"x,y"`
strings) returned by the snapshot-selected native engine. It is emitted by both
warm and one-shot workers after save initialization; no live game is modified or
turn advanced. Empty means no current sight; absent means native computation did
not supply it. `tiles[].exploredBy` remains the saved exploration mask.

The existing wrapper digest in artifactRevision invalidates older cached full
states. Scene responses omit the mask until snapshot-bound full enrichment.
Consumers must not reconstruct active sight while nativeStatus is pending or
unavailable. The legacy approximation is for older responses/imports only.

2026-12-08 acceptance: IronLeague-S2G3 turn 47, custom 5.0.4. Native Polynesia
mask has 192 tiles; (15,20) is explored, not visible. The Scout at (8,22) with
Scouting I has 38 visible tiles; removing that promotion **in an isolated copy**
reduces its mask to 25 and removes (8,19). Live game was never changed.

The old browser code separately added unit-like city LOS (including the extra
hill ring); city (16,18) incorrectly exposed (15,20). Native sight instead uses
owned tiles and their neighbours, units, allied tiles and spies. Additionally,
RekMOD UnitPromotions.json lacks a comma between Mana of Tumatauenga and Haka War
Dance: libGDX accepts it, browser JSON.parse fails and silently discards the
whole promotion table. Native masks avoid both these discrepancies and all
client-side ruleset/LOS approximations.

Release must use GitHub Actions. Root Compose pins and active.json are managed
by scripts/deploy_release.py; do not rebuild from the archived dirty checkout.
Rollback is recorded beside the immutable Actions release and restores image,
Compose pointer and active.json together.
