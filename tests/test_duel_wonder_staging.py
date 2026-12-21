import asyncio
import base64
import copy
import gzip
import json
import os
from pathlib import Path

import pytest

from app.services.duel_wonder_staging import (
    DuelStagedGenerator, DuelStagedSession, checker_projection,
)
from app.services.duel_wonder_policy import (
    DuelNativeError, DuelWonderConfigurationError, DuelWonderRetry, load_policy,
)


def checkpoint():
    return {
        "gameId": "offline-test-only",
        "_duelStaging": {"format": 1},
        "gameParameters": {"players": [{"chosenCiv": "Rome", "playerType": "Human"}]},
        "civilizations": [{"civName": "Rome", "playerType": "Human"}],
        "tileMap": {
            "tileList": [{"position": {"x": 1, "y": 2}, "baseTerrain": "Plains"}],
            "startingLocations": [{"position": {"x": 1, "y": 2}, "nation": "Rome"}],
        },
    }


def all_wonders():
    policy = load_policy()
    names = set(policy.replacements)
    names.update(n for row in policy.replacements.values() for n in row)
    return [{**policy.candidates.get(n, {"ownFaith": 6, "uniques": []}),
             "name": n, "type": "NaturalWonder", "weight": 10} for n in names]


def session(tmp_path, generator):
    path = tmp_path / "staged.json"
    path.write_text(json.dumps(checkpoint()))
    config = tmp_path / "config.json"
    config.write_text("{}")
    return DuelStagedSession(generator, tmp_path, path, config, checkpoint(),
                             all_wonders(), 42)


class FakeGenerator:
    policy = load_policy()

    def __init__(self, status="ok"):
        self.calls = []
        self.status = status

    async def _java(self, cls, *args):
        self.calls.append((cls, args))
        if cls == "DuelPolicyBridge" and args[0] == "verify":
            out = Path(args[-1])
            (out / "validation.json").write_text(json.dumps({"status": "ok", "audit": []}))
        elif cls == "DuelPolicyBridge":
            out = Path(args[-1])
            (out / "result.json").write_text(json.dumps({
                "status": self.status, "audit": [{"event": "native_test", "ru": "Тест", "en": "Test"}],
            }))
            if self.status == "ok":
                (out / "replaced.json").write_text(json.dumps(checkpoint()))
        elif cls == "DuelStaging":
            out = Path(args[-1])
            (out / "game.json").write_text(json.dumps(checkpoint()))
            (out / "preview.json").write_text('{"gameId":"offline-test-only"}')
            (out / "save.txt").write_text("native-save")
            (out / "preview.txt").write_text("native-preview")


def test_projection_does_not_mutate_native_checkpoint():
    native = checkpoint()
    before = copy.deepcopy(native)
    view = checker_projection(native)
    assert view["tileMap"]["tileList"][0]["civilianUnit"] == {"name": "Settler", "owner": "Rome"}
    assert native == before
    assert "civilianUnit" not in native["tileMap"]["tileList"][0]


def test_projection_unknown_start_fails_closed():
    native = checkpoint()
    native["tileMap"]["startingLocations"][0]["position"]["x"] = 100
    with pytest.raises(DuelNativeError):
        checker_projection(native)


def test_projection_cannot_hide_actual_units():
    native = checkpoint()
    native["tileMap"]["tileList"][0]["civilianUnit"] = {"name": "Worker"}
    with pytest.raises(DuelNativeError):
        checker_projection(native)


def test_bad_policy_fails_before_engine_start(tmp_path):
    p = tmp_path / "policy.json"
    p.write_text("{}")
    with pytest.raises(DuelWonderConfigurationError):
        DuelStagedGenerator(jar_path="/does-not-exist", policy_path=p)


@pytest.mark.asyncio
async def test_cannot_finalize_before_replacement(tmp_path):
    fake = FakeGenerator()
    staged = session(tmp_path, fake)
    with pytest.raises(DuelNativeError):
        await staged.finalize()
    assert fake.calls == []


@pytest.mark.asyncio
async def test_native_pipeline_preserves_checkpoint_and_payloads(tmp_path):
    fake = FakeGenerator()
    staged = session(tmp_path, fake)
    await staged.replace_wonders()
    plan = json.loads((tmp_path / "replacement-plan.json").read_text())
    assert len(plan["forbidden"]) == 7
    assert plan["seed"] == 42
    assert plan["sources"] == []
    final = await staged.finalize()
    assert final.game_id == "offline-test-only"
    assert final.save_text == "native-save"
    assert final.preview_text == "native-preview"
    assert "civilianUnit" not in final.save_dict["tileMap"]["tileList"][0]
    assert [c[0] for c in fake.calls] == ["DuelPolicyBridge", "DuelStaging", "DuelPolicyBridge"]
    with pytest.raises(DuelNativeError):
        await staged.finalize()
    with pytest.raises(DuelNativeError):
        await staged.replace_wonders()


@pytest.mark.asyncio
async def test_native_exhaust_stops_before_finalize(tmp_path):
    fake = FakeGenerator("retry")
    staged = session(tmp_path, fake)
    with pytest.raises(DuelWonderRetry) as exc:
        await staged.replace_wonders()
    assert exc.value.audit[-1]["event"] == "native_test"
    with pytest.raises(DuelNativeError):
        await staged.finalize()
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_native_invalid_status_is_fatal(tmp_path):
    fake = FakeGenerator("nonsense")
    staged = session(tmp_path, fake)
    with pytest.raises(DuelNativeError):
        await staged.replace_wonders()
    assert not staged._replaced


@pytest.mark.asyncio
async def test_subprocess_timeout_reaped(tmp_path):
    # Exercise cancellation/reaping without running Java or any network service.
    import sys
    generator = DuelStagedGenerator(jar_path=tmp_path / "unused.jar", timeout=0.1)
    generator.root = tmp_path
    with pytest.raises(asyncio.TimeoutError):
        await generator._run(sys.executable, "-c", "import time; time.sleep(30)")


def test_projection_native_omitted_zero_coordinates():
    native = checkpoint()
    native['tileMap']['tileList'][0].pop('position')
    native['tileMap']['startingLocations'][0].pop('position')
    view = checker_projection(native)
    assert view['tileMap']['tileList'][0]['civilianUnit']['owner'] == 'Rome'


@pytest.mark.asyncio
async def test_final_native_rejection_retries_without_returning_payload(tmp_path):
    class RejectFinal(FakeGenerator):
        async def _java(self, cls, *args):
            await super()._java(cls, *args)
            if cls == 'DuelPolicyBridge' and args[0] == 'verify':
                (Path(args[-1]) / 'validation.json').write_text(json.dumps({
                    'status': 'retry', 'audit': [{'event': 'final_rejected'}]}))
    staged = session(tmp_path, RejectFinal())
    await staged.replace_wonders()
    with pytest.raises(DuelWonderRetry):
        await staged.finalize()
    assert not staged._finalized


# Native regression is opt-in and entirely offline. Example:
# DUEL_TEST_JARS=/fixtures/UncivOfficial.jar:/fixtures/UncivCustom.jar \
# DUEL_TEST_RULESETS='Civ V - Gods & Kings|RekMOD iron' python -m pytest -q \
#     tests/test_duel_wonder_staging.py
# Prepared mods/ must be beside the selected JAR; no server or account is used.
_NATIVE_JARS = [p for p in os.environ.get(
    "DUEL_TEST_JARS", os.environ.get("DUEL_TEST_JAR", "")
).split(os.pathsep) if p]
_NATIVE_RULESETS = os.environ.get(
    "DUEL_TEST_RULESETS", "Civ V - Gods & Kings"
).split("|")


def assert_pristine_native(state):
    assert state.get("turns", 0) == 0
    for civ in state["civilizations"]:
        for field in ("exploredTiles", "naturalWonders", "cities", "notifications"):
            assert not civ.get(field), (civ["civName"], field)
    for tile in state["tileMap"]["tileList"]:
        for field in ("exploredBy", "civilianUnit", "militaryUnit", "airUnits"):
            assert not tile.get(field), field


@pytest.mark.skipif(not _NATIVE_JARS, reason="opt-in exact native JAR fixture")
@pytest.mark.parametrize("jar", _NATIVE_JARS or [None])
@pytest.mark.parametrize("ruleset", _NATIVE_RULESETS)
@pytest.mark.asyncio
async def test_native_starts_metadata_and_pristine(tmp_path, jar, ruleset):
    # Compile only the staging class: this regression must not depend on the
    # replacement implementation or ever call the publication layer.
    generator = DuelStagedGenerator(jar_path=jar)
    generator.root = tmp_path
    await asyncio.to_thread(generator._prepare_files)
    source = Path(__file__).resolve().parents[1] / "app/game/native_engine/DuelStaging.java"
    await generator._run("javac", "-cp", str(tmp_path / "engine.jar"), "-d",
                         str(tmp_path / "classes"), str(source))
    config = {
        "gameParameters": {
            "difficulty": "Prince", "speed": "Standard", "baseRuleset": ruleset,
            "numberOfCityStates": 2, "noBarbarians": False,
            "isOnlineMultiplayer": False,
            "players": [
                {"chosenCiv": "Rome", "playerType": "Human"},
                {"chosenCiv": "Egypt", "playerType": "Human"},
                {"chosenCiv": "Spectator", "playerType": "Human"},
            ],
        },
        "mapParameters": {
            "type": "Pangaea", "shape": "Rectangular", "baseRuleset": ruleset,
            "mapSize": {"name": "Custom", "radius": 15, "width": 44, "height": 28},
            "worldWrap": True, "noNaturalWonders": True,
        },
    }
    config_path = tmp_path / "config.json"
    staged_dir = tmp_path / "staged"
    for seed in range(982, 992):
        config["mapParameters"]["seed"] = seed
        config_path.write_text(json.dumps(config))
        try:
            await generator._java("DuelStaging", "stage", str(config_path), str(staged_dir))
            break
        except DuelWonderRetry:
            continue
    else:
        pytest.fail("No valid native starting-location fixture in bounded seed range")
    staged_path = staged_dir / "staged.json"
    staged = json.loads(staged_path.read_text())
    assert_pristine_native(staged)
    names = {c["civName"] for c in staged["civilizations"]}
    assert {"Rome", "Egypt", "Spectator", "Barbarians"} <= names
    city_states = names - {"Rome", "Egypt", "Spectator", "Barbarians"}
    assert len(city_states) == 2
    starts = {s["nation"] for s in staged["tileMap"]["startingLocations"]}
    assert starts == {"Rome", "Egypt"} | city_states

    finalized = tmp_path / "finalized"
    await generator._java("DuelStaging", "finalize", str(staged_path),
                          str(config_path), str(finalized))
    saved = json.loads((finalized / "game.json").read_text())
    preview = json.loads((finalized / "preview.json").read_text())
    for filename, state in (("save.txt", saved), ("preview.txt", preview)):
        assert json.loads(gzip.decompress(base64.b64decode(
            (finalized / filename).read_text()))) == state
    assert saved["gameId"] == preview["gameId"] == staged["gameId"]
    assert {c["civName"] for c in saved["civilizations"]} == names
    assert "_duelStaging" not in saved
    unit_owners = {t[k]["owner"] for t in saved["tileMap"]["tileList"]
                   for k in ("civilianUnit", "militaryUnit") if t.get(k)}
    assert {"Rome", "Egypt"} | city_states <= unit_owners
    assert "Spectator" not in unit_owners
    assert json.loads(staged_path.read_text()) == staged
    assert_pristine_native(staged)

    async def rejected(state, label, error):
        bad_path = tmp_path / (label + ".json")
        bad_path.write_text(json.dumps(state))
        output = tmp_path / label
        with pytest.raises(DuelNativeError, match=error):
            await generator._java("DuelStaging", "finalize", str(bad_path),
                                  str(config_path), str(output))
        assert not any((output / name).exists() for name in
                       ("game.json", "preview.json", "save.txt", "preview.txt"))

    # Keep protected metadata consistent deliberately, to exercise requireStarts
    # itself rather than the earlier protected-field comparison.
    for missing in ("Rome", sorted(city_states)[0]):
        bad = copy.deepcopy(staged)
        bad["tileMap"]["startingLocations"] = [
            s for s in bad["tileMap"]["startingLocations"] if s["nation"] != missing]
        bad["_duelStaging"]["startingLocations"] = json.dumps(bad["tileMap"]["startingLocations"])
        await rejected(bad, "missing-" + missing,
                       "Map generator did not place a start for " + missing)

    bad = copy.deepcopy(staged)
    bad["tileMap"]["startingLocations"].append(copy.deepcopy(bad["tileMap"]["startingLocations"][0]))
    bad["_duelStaging"]["startingLocations"] = json.dumps(bad["tileMap"]["startingLocations"])
    await rejected(bad, "duplicate", "Ambiguous start for")

    bad = copy.deepcopy(staged)
    bad["civilizations"][0]["naturalWonders"] = ["pre-existing-discovery"]
    bad["_duelStaging"]["civilizations"] = json.dumps(bad["civilizations"])
    await rejected(bad, "discovered", "Checkpoint has pre-existing civ state: naturalWonders")

    bad = copy.deepcopy(staged)
    bad["civilizations"][0]["civName"] = "Missing test nation"
    bad["_duelStaging"]["civilizations"] = json.dumps(bad["civilizations"])
    await rejected(bad, "unknown-nation", "Missing nation in effective ruleset")
