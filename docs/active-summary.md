# Active-game roster latency

`GET /internal/active-summary` is informational, not an access-control source.
It selects each game's source before reading the save: external games use the
configured host; synchronized local games retain the existing `SYNC` preference.
No native engine is invoked.

External summaries use a 120-second freshness window, keyed by game name, status
and host. Expired successful summaries are returned immediately while a single
shared refresh runs. Failed/missing reads preserve the last successful value and
its timestamp. Stale values can consequently persist during an upstream outage.

A cold list request waits at most approximately two seconds **total**, returning
completed games in index order and omitting those still unavailable. External
refreshes continue after this deadline or viewer cancellation; a later poll picks
up their results. Local/per-game failures (including IO queue saturation) do not
fail the whole list. Refresh concurrency remains capped at six; an individual
refresh has a 120-second timeout once it acquires a slot.

`GET /internal/game-summary/{name}` remains uncached and fresh for ACL decisions;
it does not use this informational cache or partial-result policy.

Regression tests: `tests/test_summary_parallel.py` covers singleflight, concurrency,
stale/error handling, cold deadlines, cancellation, and source changes.
