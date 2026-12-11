# Read-only city specialists and Great People

Both fields are additive native city projections joined by owner + coordinate,
behind unchanged current/history spectator ACL and snapshotId checks. Scene,
unavailable engine and missing city overlay leave null, not empty lists or zero.
Wrapper content hashes invalidate immutable native artifacts on deployment.

## Native specialist details

`specialistDetails`: null or sorted array of `{name, assigned, slots, color,
yields, greatPersonPoints}`. Slots come from `population.getMaxSpecialists()`,
assignments from `getNewSpecialists()`. This is city-wide, NOT occupancy of a
particular building. Native missing-ruleset specialists are skipped.

`yields` is `cityStats.getStatsOfSpecialist(name)`: per-specialist Stats including
StatsFromSpecialist/StatsFromObject bonuses and native conditional filters. Like
Unciv SpecialistAllocationTable it is not multiplied by final city-wide yield
percentages and not net of citizen consumption. `greatPersonPoints` is the
specialist's base per-person native counter; GP percentages belong to breakdown
below. RGB comes from native Specialist.color. Unknown yields remain null.

## Great People

`greatPeople`: null or array `{name, points, rate, threshold, scope, sources}`.
Rates and sources are native `GreatPersonPointsBreakdown(city)`, including fixed
point rounding, buildings, specialists, diplomacy and conditional percentages.
Sources contain `{source, kind: base|percent, value}`; percentages must not be
presented as extra flat points. `rate` is always this city's contribution.

`points` scope is explicitly `city` or `civilization`. Official deployed engine
has no city pool API, so reads `civ.greatPeople.greatPersonPointsCounter`. Custom
uses native `usesCityPoints(unit)` and `city.storedGreatPersonPoints`, honoring
CivWideGreatPersonPoints on equivalent units. Only NoSuchMethodException permits
the official fallback; an invocation failure is unknown rather than a guessed
scope. `threshold` uses native `getPointsRequiredForGreatPerson` for game speed,
group counter and engine version; no JS/Python threshold formula exists.

Rows include breakdown names (even if their modified rate is zero), and valid
unit types with stored progress even after allocation removal. Other cities'
city-local progress is never copied. Civilisation-pooled values can appear in
multiple city screens; they are the same pool, not multiple city reserves.
Unknown individual progress/threshold remain null; field failure is atomic null.
No generation/spawn/turn/assignment methods are invoked.

## Evidence and repeatable tests

`tests/native/SpecialistsGreatPeopleSmoke.java` compiles against both deployed
JARs with StatDaemon and checks 69 historical cities: 180 specialist types,
319 GP rows, 87 percentage sources. It independently compares native slots,
yields, rates, thresholds, sources, pooled progress and read stability. Custom
in-memory test sets distinct city/empire counters and applies the native
CivWideGreatPersonPoints exception to the civilization's equivalent unit.
Only temporary in-memory test data is mutated; no gameplay save is written.

Compile to isolated OUT, run from prepared engine directory containing jsons/
and mods/: `java -Xmx512m -cp JAR:OUT SpecialistsGreatPeopleSmoke SAVE_PATH`.
The archived turn-141 fixture is speed-normalized in a temporary copy only.
Backend projection tests preserve null/zero/empty, pending scene and city/owner
isolation; existing ACL tests exercise current/history scene/full denial.
Browser validation is separate: no Playwright/Camoufox was authorized or used.
Operator release evidence: reports/city-specialists-gp-20261211/.
