# Full game-service baseline recovery (2026-12-02)

## Scope and provenance

- Original checkout (read-only): `/home/forclaude/.openclaw/workspace-unciv/unciv-game-service`, HEAD `2e78884070c3f8b245d94a0659baf1d352c8b1ee`.
- Recovery starts at replay release `ce89c2e4425450c74741969b4a43f3e2d3a15485` (includes scene/full, persistent artifacts, ACL fix and lazy snapshot manifests).
- Isolated worktree: `/tmp/recovery-full-game-baseline`; branch `recovery/full-game-baseline`.
- This recovery performs implementation/tests/local commit only. No push, build, deployment, runtime configuration change or browser execution.
- Inventory covers ALL original tracked dirty files and nonignored untracked files, not only the identified regressions. All tracked baseline tests remain present; release modifications to replay-current tests are retained.

## Every original tracked dirty diff

| File | Resolution |
| --- | --- |
| `README.md` | Restored verbatim: ruleset lifecycle, classic fallback provenance, accumulated ranking contract. |
| `app/game/fetcher.py` | Restored speed/ruleset preservation in spectator exports; retained release save-fetch/decode optimizations. |
| `app/game/native_stats.py` | Retained replay implementation unchanged: already includes live classic/iron selection, ready-marker gate, whole-JSON invalidation, eager snapshot sync, jar-change snapshot retention. Intentionally replaces request-time GitHub cloning with offline bundled fallback, and old mutable count cache with compressed byte-limited revision/content cache, serialized compute and absolute daemon deadlines. |
| `app/launchers/local.py` | Restored verbatim: exact SHA fetch/detached checkout, correct repo suffix, inherited JSON extraction, completed-clone publication and eager native sync. |
| `app/launchers/ssh.py` | Restored verbatim: SHA fetch/detached checkout, quoted branch/repository/path and inherited JSON extraction from selected jar. |
| `app/routers/games.py` | Restored verbatim: jar update BEFORE rules preparation, map_parameters in info and snapshot APIs, rules-preserving spectate contract. |
| `app/routers/internal.py` | Merged parallel active-summary, six-fetch semaphore, shielded refresh coalescing into latest replay implementation; retained bounded IO/native lanes, fresh-source/ACL summary behavior. |
| `app/routers/spectator.py` | Retained replay implementation unchanged: already includes live speed lookup, non-iron remap exclusion and accumulated endpoint. Intentionally replaces default executor with bounded IO lane, mutable state building with identity-neutral scene/full artifacts, eager manifest decoding with archive-byte hashes; retains latest fail-closed ACL and snapshot guards. |
| `docker-compose.yml` | Restored verbatim: external proxy credential env-file reference replaces hardcoded proxy addresses; ports, volumes, network preserved. No credential content copied. |

## Every original untracked file

| File | Resolution |
| --- | --- |
| `app/game/native_engine/mods/RekMOD/Credits.md` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/SOURCE.md` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Beliefs.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Buildings.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/CityStateTypes.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Difficulties.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Eras.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Events.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/GlobalUniques.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/GreatPeopleNames.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/ModOptions.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Nations.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Policies.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Quests.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Religions.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Ruins.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Specialists.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Techs.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Terrains.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/TileImprovements.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/TileResources.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/UnitPromotions.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/UnitTypes.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/Units.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/VictoryTypes.json` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/translations/English.properties` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/translations/French.properties` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/translations/Italian.properties` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/translations/Korean.properties` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/translations/Polish.properties` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/translations/Russian.properties` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/translations/Simplified_Chinese.properties` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/translations/Spanish.properties` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/game/native_engine/mods/RekMOD/jsons/translations/completionPercentages.properties` | Already present in replay release; retained byte-for-byte identical to original. |
| `app/services/accumulated_timeline.py` | Already present in replay release; retained byte-for-byte identical to original. |
| `tests/test_accumulated_timeline.py` | Already present in replay release; retained byte-for-byte identical to original. |
| `tests/test_classic_integration.py` | Restored verbatim (missing from replay release). |
| `tests/test_map_metadata.py` | Restored verbatim (missing from replay release). |
| `tests/test_mod_revision.py` | Restored all original tests; added SSH checkout / concurrency edge-case coverage. |
| `tests/test_replay_mod_install.py` | All original tests retained; added explicit cold-replay no-network regression. |
| `tests/test_summary_parallel.py` | Restored all original tests; added SSH checkout / concurrency edge-case coverage. |

## Release-only changes retained

All changes already committed on the replay branch remain intact; no original file was wholesale copied over an evolved release implementation. In particular `native_stats.py` and `spectator.py` are byte-for-byte unchanged from the release. The following release-versus-original-HEAD paths are retained (the tables above explain merged dirty additions):

- `app/config.py`
- `app/game/fetcher.py`
- `app/game/native_engine/mods/RekMOD/Credits.md`
- `app/game/native_engine/mods/RekMOD/SOURCE.md`
- `app/game/native_engine/mods/RekMOD/jsons/Beliefs.json`
- `app/game/native_engine/mods/RekMOD/jsons/Buildings.json`
- `app/game/native_engine/mods/RekMOD/jsons/CityStateTypes.json`
- `app/game/native_engine/mods/RekMOD/jsons/Difficulties.json`
- `app/game/native_engine/mods/RekMOD/jsons/Eras.json`
- `app/game/native_engine/mods/RekMOD/jsons/Events.json`
- `app/game/native_engine/mods/RekMOD/jsons/GlobalUniques.json`
- `app/game/native_engine/mods/RekMOD/jsons/GreatPeopleNames.json`
- `app/game/native_engine/mods/RekMOD/jsons/ModOptions.json`
- `app/game/native_engine/mods/RekMOD/jsons/Nations.json`
- `app/game/native_engine/mods/RekMOD/jsons/Policies.json`
- `app/game/native_engine/mods/RekMOD/jsons/Quests.json`
- `app/game/native_engine/mods/RekMOD/jsons/Religions.json`
- `app/game/native_engine/mods/RekMOD/jsons/Ruins.json`
- `app/game/native_engine/mods/RekMOD/jsons/Specialists.json`
- `app/game/native_engine/mods/RekMOD/jsons/Techs.json`
- `app/game/native_engine/mods/RekMOD/jsons/Terrains.json`
- `app/game/native_engine/mods/RekMOD/jsons/TileImprovements.json`
- `app/game/native_engine/mods/RekMOD/jsons/TileResources.json`
- `app/game/native_engine/mods/RekMOD/jsons/UnitPromotions.json`
- `app/game/native_engine/mods/RekMOD/jsons/UnitTypes.json`
- `app/game/native_engine/mods/RekMOD/jsons/Units.json`
- `app/game/native_engine/mods/RekMOD/jsons/VictoryTypes.json`
- `app/game/native_engine/mods/RekMOD/jsons/translations/English.properties`
- `app/game/native_engine/mods/RekMOD/jsons/translations/French.properties`
- `app/game/native_engine/mods/RekMOD/jsons/translations/Italian.properties`
- `app/game/native_engine/mods/RekMOD/jsons/translations/Korean.properties`
- `app/game/native_engine/mods/RekMOD/jsons/translations/Polish.properties`
- `app/game/native_engine/mods/RekMOD/jsons/translations/Russian.properties`
- `app/game/native_engine/mods/RekMOD/jsons/translations/Simplified_Chinese.properties`
- `app/game/native_engine/mods/RekMOD/jsons/translations/Spanish.properties`
- `app/game/native_engine/mods/RekMOD/jsons/translations/completionPercentages.properties`
- `app/game/native_stats.py`
- `app/game/parser.py`
- `app/main.py`
- `app/routers/backups.py`
- `app/routers/internal.py`
- `app/routers/spectator.py`
- `app/services/accumulated_timeline.py`
- `app/services/replay_artifacts.py`
- `docs/replay-artifacts.md`
- `tests/test_accumulated_timeline.py`
- `tests/test_replay_artifacts.py`
- `tests/test_replay_current.py`
- `tests/test_replay_mod_install.py`

## Verification and coverage

Command: `REPLAY_CACHE_DIR='' PYTHONPATH=/tmp/classic-game-test-deps:$PWD /tmp/replay-game-venv/bin/python -m pytest -q`.

- Classic integration: live rules without Speeds.json, upstream table deletion, classic/iron switching, any-JSON invalidation, daemon/cache invalidation, no downgrade on vanished clone, standard-speed preservation, dynamic iron speed lookup, jar-before-mod/builtin ordering including noupdate, fresh clone on each start, export speed/ruleset preservation, jar update retaining replay mods, ready-marker/eager sync.
- Revision installs: exact local commit checkout, branch path, failed fetch, builtin extraction retaining installed mod; SSH commit/branch contract and selected jar extraction with spaced paths.
- Metadata: real tileMap.mapParameters in both APIs; rectangular/hex/custom maps and missing/None legacy metadata without mutation.
- Active summary: parallel overlap/order, coalescing eight viewers, cache reuse, six-fetch limit and disconnected-viewer cancellation isolation.
- Replay suite retained: content/revision identity, scene/full separation, authorization before cache, snapshot conflicts, metadata without eager decode, completed Current, byte quotas/restart/corruption, singleflight/cancellation/backpressure, noncacheable native failures, accumulated/deaths, exports, native mod install.
- All other baseline modules retained: notifications, map checking, difficulty patches, proxy guard, resource yields, trades and visible scores.

The initial 108-test preserved suite passed. Additional SSH coverage exposed an environment-only conflict between system pyOpenSSL and isolated newer cryptography; running the same dependency directory through the existing isolated Python virtualenv avoids system-package leakage (no production dependency changes).

Final full-suite result: **112 passed, 5 subtests passed**, one existing Pydantic class-config deprecation warning (1.81 s). `git diff --check` passes. All original dirty/untracked file fingerprints remain unchanged, all original tracked tests are present, and release `native_stats.py`/`spectator.py` are byte-identical to `ce89c2e`.

## Deployment handoff (not performed here)

Use the parent’s authorized GitHub Actions release procedure after integrating this commit. `docker-compose.yml` retains the original absolute proxy env-file dependency; confirm it exists on the deployment host without printing its content. Preserve any active Compose override and replay cache mount; the repository Compose alone does not establish persistent cache delivery. See `replay-artifacts.md` for runtime/cache constraints. Actual production behavior and JVM execution are not claimed by this mocked/unit suite.
