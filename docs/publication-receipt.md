# Internal publication readback receipt

`POST /tasks/{task_id}/publication-receipt`
with `{"game_id":"final-id","host":null}` (or an external server URL)
returns `{"task_id":"...","receipt":{...}}`.

Requires the configured X-API-Key; fails closed with 401 even when legacy
API authentication is disabled. Missing task: 404. Invalid body: 422.
Hidden from OpenAPI; responses use private, no-store. Never expose this route
through a public proxy or copy the receipt to ordinary task logs/callbacks.

The receipt uses the existing successful_map_summary fields, plus task_id,
source_game_id and source_snapshot_sha256 on verified success. snapshot_sha256
is SHA-256 of the final readback save text; source_snapshot_sha256 is the exact
native final artifact's existing summary hash. Replacement pairs are copied
only from that task's captured successful attempt, never inferred from the
published map or candidate logs.

Evidence is private task state, captured only when the serialized final
artifact agrees with its decoded staged save and successful summary. It is
lost on task expiry/service restart; legacy tasks and missing or inconsistent
evidence return replacement_status=unavailable, replacements=null,
snapshot_sha256=null, and a non-sensitive reason. Never treat this as "none".

Verification reads the selected final save once, checks the entire decoded
document against that successful artifact, and permits exactly:
- top-level gameId changed to the requested game_id;
- when host is non-null, gameParameters.multiplayerServerUrl changed to that
  exact host, matching core's _publish_to_external implementation.

IMPORTANT: multiplayerServerUrl is inside gameParameters in actual Unciv/core
saves, not top-level. Top-level URL changes, other gameParameters changes,
wrong host, changed tiles, turns, players, and missing fields all fail closed.
With host=null no URL mutation is allowed. No normalization drops fields.

This operation never generates/publishes games, writes saves/previews/archives,
or appends to the generation audit. Call only after core's final ID swap and/or
external publication. It attests the readback snapshot at that moment, not a
permanent guarantee against subsequent game turns.

Tests: tests/test_publication_receipt.py uses mocked remote I/O and a temporary
local MultiplayerFiles directory only.
