# Read-only city borders and religion

Additive native fields on `cities[]`; existing owner + coordinate overlay, current/history
ACL, snapshotId and city ID lifecycle remain unchanged. Scene, unavailable native engine
and missing city overlay leave null, not zero or a guessed value. Native wrapper hashing
invalidates on-demand derived artifacts; no historical save or game data is rewritten.

## Borders

`borderExpansion`: null or `{storedCulture, culturePerTurn, cultureToNextTile, turns,
hasChoosableTiles, nextTile: {x,y}|null}`.

Stored culture, modified threshold and candidates come from CityExpansionManager;
rate is the unrounded native CityStats culture. ETA reproduces CityStatsTable's
float division, ceil and minimum one turn; it is null when rate <= 0 or no tile is
choosable. This presentation formula lives in Java, never Python/JS. `nextTile` is
native `chooseNewTileToOwn()` (read-only deterministic ranking), also present when
culture is stopped. No candidates means known `hasChoosableTiles=false`, null ETA
and next tile. An unavailable block is null and must not be shown as stopped.
Mod uniques, speed, city-state modifiers and native tile ranking stay in the engine.

## Religion

`religion` on the map plate now comes exclusively from `getMajorityReligionName()`.
The previous Python maximum-raw-pressure heuristic was removed: the highest pressure
can fail the engine's follower majority condition, or be atheism. Scene leaves null.

`religionDetails`: null or `{enabled, majority, holyCityOf, blockedHolyCity, religions}`.
Majority and holy city identities are null or `{name, displayName, iconName}` from native
Religion APIs, so pantheons and customized names retain their actual icon/display name.
Holy-city religion is independent of majority. `blockedHolyCity` distinguishes active
and former holy cities; null block is unavailable, while null majority is known none.
Rows come from `getNumberOfFollowers()`, stably sorted by descending native followers
as CityReligionInfoTable. Each identity also has `followers`, `pressure` (accumulated),
`pressurePerTurn` (native `getPressuresFromSurroundingCities()`), and `hasPressure`.
The original UI displays **incoming** pressure, not accumulated pressure. The boolean
preserves original blank cell versus an explicitly present zero incoming value.
No follower allocation, pressure math, majority thresholds or religion rules are copied.

## Verified engine versions and sources

Running JARs report **5.0.4** and **5.0.4-custom**, not an assumed server 5.0.8.
Reference paths under `core/src/com/unciv/` in yairm210/Unciv tag `5.0.4` and
ICanSeeForever/Unciv tag `5.0.4-custom`:
- `logic/city/managers/CityExpansionManager.kt`
- `logic/city/managers/CityReligionManager.kt`
- `ui/screens/cityscreen/CityReligionInfoTable.kt`
- `ui/screens/cityscreen/CityStatsTable.kt`

The first three are byte-identical across these tags. No turn, ownership, culture
consumption or pressure mutator is called by the new exporter.

## Verification

`PYTHONPATH=. python -m pytest -q`: projection null/empty/zero, raw pressure rejection,
owner/coordinate/capture isolation, current/history ACL and existing regression suite.
Compile StatDaemon and `tests/native/BordersReligionSmoke.java` against each actual JAR
into isolated OUT; run from prepared engine directory containing jsons/ and mods/:

```
java -Xmx512m -cp JAR:OUT BordersReligionSmoke TEMP_ENCODED_SAVE
```

Real turn-106 RekMOD iron archive: 61 cities, 138 religion rows, 7 holy cities per JAR.
Independent API comparisons plus in-memory regressions cover no religion, max pressure
without majority, native majority, holy city differing from majority, former holy city,
zero culture, ready ETA clamp, exhausted territory, unchanged input and repeatability.
Full daemon protocol validates every new field and map religion consistency. Temporary
fixtures only; no active save or archive mutation. Operator evidence and rollback
pointers: `reports/city-borders-religion-20261221/` in the operator workspace.
