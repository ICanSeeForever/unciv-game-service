# Optional custom engine

`POST /games/start` accepts `engine_variant` (`official`, the default, or
`custom-5.0.4`). The custom distribution is local-launcher-only. Unsupported
variants, SSH custom requests and non-allowlisted custom URLs return 422 before
creating a task. `jar_url` may be omitted for custom (the registry supplies it),
or must equal:

https://github.com/ICanSeeForever/Unciv/releases/download/5.0.4-custom/UncivCustom.jar

This is a **direct JAR**, not a distribution ZIP. Downloads and launches verify
SHA256 `2a8675236d1f8980268d407d5b9f6adcfaaef6018508315216c629ec7658d8a3`.
`noupdate=true` requires an already installed valid custom JAR. Failed custom
preparation never launches the official jar.

## Isolation and persistence

- `CIV_PATH/engines/custom-5.0.4/`: pinned JAR, builtins, launch mods, private
  native stats working directory (`stats/`, including retained replay mod copies).
- `CIV_PATH/engine-provenance/<UUID>.json`: atomically recorded on each successful
  creation attempt, before reading/checking the generated map. Names/renames have
  no effect. Preserve this directory in backups and across deployments.
- Native worker modules have independent caches, locks, readiness, classpaths and
  JVMs. Official settings and `/opt/unciv/Unciv.jar` are not modified by custom
  creation. Shared wrapper sources are compiled against each selected JAR.
- All native entry points (including internal scores/duels) dispatch from the
  save version or persisted UUID, not from the last-created game's engine.
- Custom version markers also identify imported/restarted games with new UUIDs.
  Spectator archive imports copy custom provenance when rewriting UUIDs.
  A historical explicit official version with compatibility <=4 stays official
  even when the UUID has newer custom provenance. Compatibility 5 without an
  identifiable custom engine, unknown custom versions, and corrupted provenance
  fail closed. Custom snapshots do not receive official iron-speed remapping.
- Artifact fingerprints include variant, actual JAR bytes, rules and wrappers.
  Failure produces no approximate official native stats or persistent success
  artifact. JAR/rules changes invalidate only the matching worker.

No background download or game publication occurs on replay. A cold import
requires installing the pinned custom JAR first (normal custom creation does so).
To disable new custom games, remove the option in core; retain engine/provenance
storage while custom historical replays are needed. Registry and custom launcher
are separate modules; removing custom support should reject custom saves rather
than redirecting them to official calculations.

## Verification

`PYTHONPATH=/tmp/classic-game-test-deps /tmp/replay-game-venv/bin/python -m pytest -q`
(or `python -m pytest -q` in a normal environment with requirements and pytest).
Tests cover request validation, restart provenance, historical snapshots sharing
UUID, alternating custom/official/custom workers, fail-closed behavior, digest
validation and engine cache invalidation. Production release remains GitHub
Actions only; local tests and commits are not deployment evidence.

### Real JAR smoke (2026-12-02)

The pinned download matched its release digest. Both Java wrappers compiled
against it with JDK 21. An existing 26-civilization iron snapshot was loaded
as a compatibility-5 `5.0.4-custom` fixture, with
`greatPersonPointsInCities=true`, then loaded unchanged through the official
JAR, then through custom again: **26 civs / ready in all three runs**. Variant
fingerprints differed; the repeated custom fingerprint was stable. Both JVMs
were killed after the run. No game was created or published.

The pinned custom JAR's `com.unciv.json.UncivJsonKt.json()` bytecode enables
`setIgnoreUnknownFields(true)` itself; wrappers keep using the native loader
without stripping custom fields. Reproduce using `scripts/smoke_custom_engine.py`
with local JARs and a local archive. Fixture saves are not committed.

### Replacement asset (2026-12-02 10:12 UTC)

Release asset 821676894 replaced the earlier JAR under the same URL.
The current pin was verified against downloaded bytes and GitHub asset digest.
Replacing assets in-place requires updating this pin and releasing game-service;
prefer a distinct release tag for future incompatible custom builds.
The real-JAR smoke above describes the original asset, not this replacement.
