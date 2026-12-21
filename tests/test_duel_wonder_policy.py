import copy
import json
import random

import pytest

from app.services.duel_wonder_policy import (
    POLICY_PATH, SOURCE_ORDER, DuelWonderConfigurationError, DuelWonderRetry,
    build_plan, effective_weights, load_policy, weighted_permutation,
)


def wonders():
    names = set(SOURCE_ORDER)
    names.update(n for values in load_policy().replacements.values() for n in values)
    policy = load_policy()
    return [{**policy.candidates.get(n, {"ownFaith": 6, "uniques": []}),
             "name": n, "weight": 5 if n == "Cerro de Potosi" else 10,
             "type": "NaturalWonder"} for n in sorted(names)]


def tile(name, x=1, y=2):
    return {"naturalWonder": name, "position": {"x": x, "y": y}}


def test_approved_mapping_and_order():
    policy = load_policy()
    assert tuple(policy.replacements) == SOURCE_ORDER
    assert policy.replacements["Mount Fuji"] == ("Grand Mesa", "Cerro de Potosi")
    assert policy.replacements["Sri Pada"][-1] == "Rock of Gibraltar"
    assert "Krakatoa" not in policy.replacements and "Great Barrier Reef" not in policy.replacements
    assert all("minimumStartDistance" not in v and "spacingHeightDivisor" not in v
               for v in policy.candidates.values())
    assert all("Krakatoa" not in v and "Great Barrier Reef" not in v
               for v in policy.replacements.values())


@pytest.mark.parametrize("mutate", [
    lambda d: d.update(weight=10),
    lambda d: d.update(version=True),
    lambda d: d.update(version=2),
    lambda d: d["replacements"].pop("Uluru"),
    lambda d: d["replacements"].update(Unknown=["Old Faithful"]),
    lambda d: d["replacements"].update(Uluru=["Krakatoa"]),
    lambda d: d["replacements"]["El Dorado"].append("Old Faithful"),
    lambda d: d["replacements"].update(Uluru=[{}]),
    lambda d: d["candidates"].pop("Grand Mesa"),
    lambda d: d["candidates"].update(Uluru={}),
    lambda d: d["candidates"]["Grand Mesa"].pop("uniques"),
    lambda d: d["candidates"]["Grand Mesa"].update(skipNeighbors=True),
    lambda d: d["candidates"]["Grand Mesa"].update(minimumStartDistance=0),
    lambda d: d["candidates"]["Grand Mesa"].update(occursOn=["Unknown"]),
    lambda d: d["candidates"]["Grand Mesa"].update(ownFaith=True),
    lambda d: d["candidates"]["Grand Mesa"].update(groupSize=[True, 1]),
    lambda d: d["candidates"]["Grand Mesa"].update(noResource=False),
    lambda d: d["candidates"]["Grand Mesa"].update(spacingHeightDivisor=0),
])
def test_bad_policy_is_fatal(tmp_path, mutate):
    doc = json.loads(POLICY_PATH.read_text())
    mutate(doc)
    path = tmp_path / "policy.json"
    path.write_text(json.dumps(doc))
    with pytest.raises(DuelWonderConfigurationError):
        load_policy(path)


def test_duplicate_json_keys_fatal(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"version":1,"version":1,"replacements":[]}')
    with pytest.raises(DuelWonderConfigurationError):
        load_policy(path)


@pytest.mark.parametrize("weight", [0, -1, True, None, "10", float("nan"), float("inf")])
def test_bad_effective_weight_is_fatal(weight):
    items = wonders()
    items[0]["weight"] = weight
    with pytest.raises(DuelWonderConfigurationError):
        effective_weights(load_policy(), items)


def test_missing_effective_name_is_fatal():
    with pytest.raises(DuelWonderConfigurationError):
        effective_weights(load_policy(), wonders()[1:])


def test_full_permutation_and_current_weights():
    names = ["a", "b", "c"]
    weights = {"a": 1, "b": 10, "c": 100}
    assert sorted(weighted_permutation(names, weights, random.Random(12))) == names
    # Deterministic range of seeds, not a flaky single randomized trial.
    counts = dict.fromkeys(names, 0)
    for seed in range(1000):
        counts[weighted_permutation(names, weights, random.Random(seed))[0]] += 1
    assert counts["c"] > counts["b"] > counts["a"]


def test_permutation_precedes_occupied_filter():
    policy = load_policy()
    raw = {"tileList": [tile("El Dorado")]}
    occupied = {"tileList": [tile("Old Faithful", 10, 11), tile("El Dorado")]}
    before = copy.deepcopy(occupied)
    a, _ = build_plan(policy, wonders(), raw, seed=982)
    b, audit = build_plan(policy, wonders(), occupied, seed=982)
    assert a[0]["permutation"] == b[0]["permutation"]
    assert set(b[0]["permutation"]) == set(policy.replacements["El Dorado"])
    assert "Old Faithful" not in b[0]["candidates"]
    assert any(e["event"] == "duplicate_rejected" for e in audit)
    assert occupied == before


def test_tile_input_order_does_not_change_rng():
    tiles = [tile("Sri Pada", 8, 8), tile("El Dorado", 2, 2), tile("Mount Fuji", 9, 9)]
    a, _ = build_plan(load_policy(), wonders(), {"tileList": tiles}, seed=123)
    b, _ = build_plan(load_policy(), wonders(), {"tileList": tiles[::-1]}, seed=123)
    assert a == b
    assert [r["source"] for r in a] == ["El Dorado", "Mount Fuji", "Sri Pada"]


def test_duplicate_source_retries_whole_map():
    with pytest.raises(DuelWonderRetry):
        build_plan(load_policy(), wonders(),
                   {"tileList": [tile("El Dorado"), tile("El Dorado", 3, 4)]}, seed=1)


def test_native_omitted_zero_coordinates():
    plan, _ = build_plan(load_policy(), wonders(),
                         {'tileList': [{'naturalWonder': 'El Dorado'}]}, seed=1)
    assert plan[0]['x'] == plan[0]['y'] == 0


def test_json_target_order_is_respected(tmp_path):
    doc = json.loads(POLICY_PATH.read_text())
    doc["replacements"]["El Dorado"].reverse()
    path = tmp_path / "ordered.json"; path.write_text(json.dumps(doc))
    assert load_policy(path).replacements["El Dorado"] == tuple(doc["replacements"]["El Dorado"])


@pytest.mark.parametrize("field,value", [("occursOn", ["Grassland"]), ("turnsInto", "Ocean"),
    ("uniques", ["Must be adjacent to [0] [Water] tiles"]), ("ownFaith", 2)])
def test_effective_native_constraint_mismatch_fatal(field, value):
    items = wonders()
    next(item for item in items if item["name"] == "Grand Mesa")[field] = value
    with pytest.raises(DuelWonderConfigurationError, match="constraint mismatch"):
        effective_weights(load_policy(), items)


def test_only_own_faith_is_rejected_not_old_faithful_name():
    items = wonders()
    effective_weights(load_policy(), items)
    items.append({"name": "Unexpected Holy Wonder", "weight": 10,
                  "ownFaith": 3, "uniques": []})
    with pytest.raises(DuelWonderConfigurationError, match="own-Faith"):
        effective_weights(load_policy(), items)


def test_own_faith_effect_rejected():
    items = wonders()
    items.append({"name": "Unexpected Wonder", "weight": 10, "ownFaith": 0,
                  "uniques": ["Grants [+5 Faith] to the first civilization to discover it"]})
    with pytest.raises(DuelWonderConfigurationError, match="own-Faith"):
        effective_weights(load_policy(), items)
