# Read-only native city production catalog

`cities[].productionCatalog` is `null` in the raw/scene response and when the native
catalog API is unavailable. The full response overlays the native city's value
by **owner + tile coordinate**, using the same access checks as every other city
field. No new route, permission, save mutation, or client-side construction math.
An available empty list is `[]`, not `null`.

Each entry is:

```typescript
{
  name: string;
  kind: 'unit' | 'building' | 'wonder' | 'nationalWonder' | 'project';
  cost: number | null;
  turns: number | null;
  isPerpetual: boolean | null;
  buildable: boolean | null;
  rejectionReasons: string[] | null;
}
```

## Native semantics (official and custom 5.0.4 deployed ABI)

- Iterate ruleset units, buildings, then `PerpetualConstruction`'s native map.
  Include **only** `IConstruction.shouldBeDisplayed(cityConstructions, queue)`.
  Thus this is the native city-screen list, not all hidden/future-tech/obsolete
  ruleset objects. Queued buildings are normally hidden; queued units can remain.
- `cost`: `INonPerpetualConstruction.getProductionCost(civ, city)`, including
  native speed/civ/city modifiers. This is the total cost, not remaining work. Negative native sentinels (e.g.
  unbuildable Synagogue cost -1) become null, never a negative displayed price.
- `turns`: `CityConstructions.turnsToConstruction(name, useStoredProduction)`.
  Match `CityConstructionsTable.getConstructionButtonDTOs`: use stored production
  for buildings or units not already queued; another queued unit copy cannot
  reuse stored work. This is a standalone native selection ETA, **not** a
  cumulative queue completion time. Native infinity/negative ETA becomes null.
- `buildable`: native `isBuildable(cityConstructions)`. This does not mean queue
  capacity permits insertion or that an interactive action is currently allowed.
- `rejectionReasons`: all native `RejectionReason.errorMessage` strings for a
  displayed finite item. Keep native bracket parameters and language; no browser
  recomputation or guessed reasons. `[]` means no native rejections, `null` means
  unsupported/unavailable. Displayability already removes hidden items; the
  remaining list can include blocked-but-visible or purchase-only constructions.
- `kind`: native `Building.isWonder` / `isNationalWonder`, otherwise `building`
  or `unit`. `project` denotes native perpetual conversions/idle (Science, Gold,
  Nothing, etc.) as actually displayable. These engine versions have no separate
  finite-project type: Apollo/Manhattan/space-part entries keep their native
  building/unit classification, not an English-name heuristic.
- Perpetual entries have `isPerpetual=true`, null cost/ETA/rejectionReasons (no
  rejection sequence API) and native buildability. Finite entries have false.
- Individual unsupported metrics remain null. Failure to enumerate/filter the
  catalog returns null atomically, retaining other city data. JSON escapes control
  characters in native messages and mod names.

## Verification

- `PYTHONPATH=.venv/test-deps:. /tmp/shame40-py312/bin/python -m pytest -q`:
  **175 passed, 10 subtests passed**. Includes raw/full/unavailable projection,
  city+owner isolation and denied current/history scene/full ACL checks.
- Compiled `StatDaemon.java` and `tests/native/ProductionCatalogSmoke.java` against
  both deployed JARs in isolated `/tmp/catalog-check/{official,custom}` in the
  running container, without replacing runtime sources/classes.
- Official native smoke: real 66-city turn-143 archive; **2931 displayed entries,
  910 blocked, 198 perpetual entries; 30003 hidden city/item pairs excluded**.
  Harness independently checks every native display decision, cost, ETA, reason,
  kind and buildability, repeated reads, unchanged queues, JSON control escaping.
- Custom native smoke on the same save: **2938 displayed, 917 blocked, 198
  perpetual; 29996 hidden pairs excluded**. The different catalogs are native
  engine decisions, not normalized across versions.
- Full daemon protocol smoke also parsed complete output for all 66 cities:
  official **6.25s / 761700 bytes**, custom **6.19s / 762613 bytes** (cold JVM,
  below the existing 45s request budget). Both processes exited normally.
- Smoke input was a temporary speed-normalized copy of the historical save.
  Neither the archive nor current multiplayer data was changed.

To repeat the Java parity smoke, compile both Java sources to an isolated output
folder using `javac -cp PATH_TO_JAR -d OUT ...`, then run
`java -Xmx512m -cp PATH_TO_JAR:OUT ProductionCatalogSmoke ENCODED_SAVE_PATH`
from a prepared native engine directory containing `jsons/` and `mods/`.
