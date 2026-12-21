"""Strict replacement policy and reproducible weighted candidate ordering.

No upload, save mutation or independent reimplementation of native terrain rules.
Weights always come from the selected engine's *effective* Ruleset.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

POLICY_PATH = Path(__file__).resolve().parents[1] / "data" / "duel_wonder_replacements.json"
SOURCE_ORDER = (
    "El Dorado", "Fountain of Youth", "Mount Fuji", "Mount Kailash",
    "Mount Sinai", "Uluru", "Sri Pada",
)
_TARGET_NAMES = frozenset({"Old Faithful", "Grand Mesa", "Cerro de Potosi",
                           "Barringer Crater", "Rock of Gibraltar"})
_CONSTRAINT_KEYS = frozenset({"occursOn", "turnsInto", "uniques", "ownFaith",
                             "noResource", "minimumStartDistance", "groupSize",
                             "spacingHeightDivisor"})
_TERRAINS = frozenset({"Grassland", "Plains", "Tundra", "Desert", "Mountain"})



class DuelWonderConfigurationError(ValueError):
    """Fatal policy/ruleset incompatibility. Never retry generation."""


class DuelWonderRetry(RuntimeError):
    """Discard this whole unpublished map; a new generation may succeed."""

    def __init__(self, message: str, *, audit: list[dict] | None = None):
        super().__init__(message)
        self.audit = audit or []


class DuelNativeError(RuntimeError):
    """Fatal native bootstrap/protocol failure. Never fall back to upload."""


def event(kind: str, ru: str, en: str, **data: Any) -> dict:
    return {"event": kind, "ru": ru, "en": en, **data}


def _strict_object(pairs: list[tuple[str, Any]]) -> dict:
    result: dict = {}
    for key, value in pairs:
        if key in result:
            raise DuelWonderConfigurationError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


@dataclass(frozen=True)
class WonderPolicy:
    replacements: Mapping[str, tuple[str, ...]]
    candidates: Mapping[str, dict]
    digest: str


def load_policy(path: Path | str = POLICY_PATH) -> WonderPolicy:
    """Fail closed: ordered mappings and mandatory native constraints, no overrides."""
    try:
        raw = Path(path).read_bytes()
        doc = json.loads(raw, object_pairs_hook=_strict_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise DuelWonderConfigurationError(f"Cannot load duel wonder policy: {exc}") from exc
    if not isinstance(doc, dict) or set(doc) != {"version", "replacements", "candidates"}:
        raise DuelWonderConfigurationError("Policy keys must be version, replacements and candidates")
    if type(doc["version"]) is not int or doc["version"] != 1:
        raise DuelWonderConfigurationError("Unsupported policy version")
    mappings, constraints = doc["replacements"], doc["candidates"]
    if not isinstance(mappings, dict) or set(mappings) != set(SOURCE_ORDER):
        raise DuelWonderConfigurationError("Replacements must cover all seven sources exactly once")
    if not isinstance(constraints, dict):
        raise DuelWonderConfigurationError("Candidate constraints must be an object")
    result: dict[str, tuple[str, ...]] = {}
    for source in SOURCE_ORDER:
        targets = mappings[source]
        if (not isinstance(targets, list) or not targets
                or any(not isinstance(n, str) or n not in _TARGET_NAMES for n in targets)
                or len(targets) != len(set(targets))):
            raise DuelWonderConfigurationError(f"Invalid target collection for {source}")
        # Preserve configured order as the initial weighted-draw collection.
        result[source] = tuple(targets)
    used = {name for targets in result.values() for name in targets}
    if set(constraints) != used:
        raise DuelWonderConfigurationError("Constraints must exist exactly for referenced targets")
    for name, value in constraints.items():
        if not isinstance(value, dict) or set(value) != _CONSTRAINT_KEYS:
            raise DuelWonderConfigurationError(f"Missing/unknown constraints for {name}")
        occurs = value["occursOn"]
        if (not isinstance(occurs, list) or not occurs
                or any(not isinstance(t, str) or t not in _TERRAINS for t in occurs)
                or len(occurs) != len(set(occurs))):
            raise DuelWonderConfigurationError(f"Invalid original terrain constraints for {name}")
        uniques = value["uniques"]
        if (not isinstance(uniques, list) or not uniques
                or any(not isinstance(u, str) or not u.strip() for u in uniques)
                or len(uniques) != len(set(uniques))):
            raise DuelWonderConfigurationError(f"Invalid native unique constraints for {name}")
        # These generic native generator constraints are mandatory, not overrides.
        expected = {"turnsInto": "Mountain", "ownFaith": 0, "noResource": True,
                    "minimumStartDistance": 6, "groupSize": [1, 1], "spacingHeightDivisor": 5}
        for key, wanted in expected.items():
            actual = value[key]
            if type(actual) is not type(wanted) or actual != wanted:
                raise DuelWonderConfigurationError(f"Invalid mandatory constraint {name}.{key}")
        if any(type(n) is not int for n in value["groupSize"]):
            raise DuelWonderConfigurationError(f"Invalid groupSize for {name}")
    return WonderPolicy(result, constraints, hashlib.sha256(raw).hexdigest())


def effective_weights(policy: WonderPolicy, wonders: Sequence[dict]) -> dict[str, float]:
    """Validate all policy names against actual loaded natural-wonder objects."""
    by_name: dict[str, dict] = {}
    for item in wonders:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise DuelWonderConfigurationError("Invalid native ruleset wonder record")
        name = item["name"]
        if name in by_name:
            raise DuelWonderConfigurationError(f"Duplicate native wonder name: {name}")
        by_name[name] = item
    required = set(policy.replacements)
    required.update(n for names in policy.replacements.values() for n in names)
    missing = required - by_name.keys()
    if missing:
        raise DuelWonderConfigurationError(f"Policy names missing from effective ruleset: {sorted(missing)}")
    weights = {}
    for name in sorted(required):
        record = by_name[name]
        if record.get("type", "NaturalWonder") != "NaturalWonder":
            raise DuelWonderConfigurationError(f"Not a natural wonder: {name}")
        weight = record.get("weight")
        if (isinstance(weight, bool) or not isinstance(weight, (int, float))
                or not math.isfinite(weight) or weight <= 0):
            raise DuelWonderConfigurationError(f"Non-positive/non-finite effective weight: {name}")
        weights[name] = float(weight)
    for name, constraints in policy.candidates.items():
        record = by_name[name]
        for key in ("occursOn", "turnsInto", "uniques", "ownFaith"):
            if key not in record or record[key] != constraints[key]:
                raise DuelWonderConfigurationError(f"Native constraint mismatch: {name}.{key}")
    # Only the wonder's own intrinsic yields/uniques are inspected, never nation
    # or pantheon bonuses. Unknown Faith producers require an explicit policy.
    for name, record in by_name.items():
        faith = record.get("ownFaith")
        if (isinstance(faith, bool) or not isinstance(faith, (int, float))
                or not math.isfinite(faith)):
            raise DuelWonderConfigurationError(f"Missing/invalid own Faith yield: {name}")
        uniques = record.get("uniques")
        if not isinstance(uniques, list) or any(not isinstance(u, str) for u in uniques):
            raise DuelWonderConfigurationError(f"Missing native own uniques: {name}")
        if name not in policy.replacements and (faith > 0 or any("faith" in u.lower() for u in uniques)):
            raise DuelWonderConfigurationError(f"Unmapped own-Faith wonder: {name}")
    return weights


def weighted_permutation(names: Sequence[str], weights: Mapping[str, float],
                         rng: random.Random) -> list[str]:
    """Full sequential weighted draws, without replacement, before any filtering."""
    remaining = list(names)
    result: list[str] = []
    while remaining:
        total = math.fsum(weights[name] for name in remaining)
        draw = rng.random() * total
        cumulative = 0.0
        selected = remaining[-1]
        for name in remaining:
            cumulative += weights[name]
            if draw < cumulative:
                selected = name
                break
        remaining.remove(selected)
        result.append(selected)
    return result


def build_plan(policy: WonderPolicy, wonders: Sequence[dict], tile_map: dict, *,
               seed: int) -> tuple[list[dict], list[dict]]:
    """Stable source/coordinate ordering; native rechecks occupancy after each change."""
    if type(seed) is not int:
        raise DuelWonderConfigurationError("Replacement seed must be an integer")
    weights = effective_weights(policy, wonders)
    tiles = tile_map.get("tileList")
    if not isinstance(tiles, list):
        raise DuelNativeError("Native stage lacks tileMap.tileList")
    sources = []
    occupied = set()
    for tile in tiles:
        name = tile.get("naturalWonder")
        if not name:
            continue
        if name not in policy.replacements:
            occupied.add(name)
            continue
        position = tile.get("position", {})
        x, y = position.get("x", 0), position.get("y", 0)
        if (isinstance(x, bool) or isinstance(y, bool)
                or not isinstance(x, (int, float)) or not isinstance(y, (int, float))
                or not math.isfinite(x) or not math.isfinite(y)
                or int(x) != x or int(y) != y):
            raise DuelNativeError("Invalid source coordinates")
        sources.append((SOURCE_ORDER.index(name), int(x), int(y), name))
    sources.sort()
    audit = [event("policy", "Политика замены чудес", "Wonder replacement policy",
                   seed=seed, source_order=list(SOURCE_ORDER), policy_sha256=policy.digest,
                   weights=weights, occupied=sorted(occupied))]
    rng = random.Random(seed)
    plan = []
    seen = set()
    for index, (_, x, y, source) in enumerate(sources):
        if source in seen:
            audit.append(event("invalid_duplicate_source", "Повтор исходного чуда",
                               "Duplicate source wonder", source=source, x=x, y=y))
            raise DuelWonderRetry("Duplicate source wonder on staged map", audit=audit)
        seen.add(source)
        permutation = weighted_permutation(policy.replacements[source], weights, rng)
        available = [name for name in permutation if name not in occupied]
        audit.append(event("candidate_order", "Порядок кандидатов до фильтра повторов",
                           "Candidate order before occupied filtering", source=source,
                           x=x, y=y, order=index, seed=seed, permutation=permutation,
                           weights={name: weights[name] for name in permutation}))
        for name in permutation:
            if name in occupied:
                audit.append(event("duplicate_rejected", "Кандидат уже есть на карте",
                                   "Candidate already present on map", source=source,
                                   target=name, x=x, y=y, reason="occupied"))
        plan.append({"source": source, "x": x, "y": y, "candidates": available,
                     "permutation": permutation, "order": index})
    return plan, audit
