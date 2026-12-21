"""Opt-in real JAR regression; NO upload/authentication, only temporary stages.

DUEL_TEST_JAR=/opt/unciv/Unciv.jar pytest -q tests/test_duel_wonder_native.py
DUEL_TEST_RULESET may select an installed prepared mod, e.g. RekMOD iron.
Requires selected engine's prepared mods directory beside JAR and a JDK.
"""
import base64
import gzip
import os

import pytest

from app.services.duel_wonder_policy import SOURCE_ORDER, DuelWonderRetry
from app.services.duel_wonder_staging import DuelStagedGenerator

pytestmark = pytest.mark.skipif(not os.environ.get("DUEL_TEST_JAR"),
                                reason="opt-in exact installed JAR test")


@pytest.mark.parametrize("ruleset", os.environ.get("DUEL_TEST_RULESETS",
    os.environ.get("DUEL_TEST_RULESET", "Civ V - Gods & Kings")).split("|"))
@pytest.mark.asyncio
async def test_real_native_precheck_replace_roundtrip_finalcheck(ruleset):
    from app.services.map_checker import check_map
    config = {
        "gameParameters": {
            "difficulty": "Prince", "speed": "Standard",
            "baseRuleset": ruleset,
            "players": [
                {"chosenCiv": "Rome", "playerType": "Human", "playerId": "00000000-0000-0000-0000-000000000001"},
                {"chosenCiv": "Egypt", "playerType": "Human", "playerId": "00000000-0000-0000-0000-000000000002"},
                {"chosenCiv": "Spectator", "playerType": "Human", "playerId": "00000000-0000-0000-0000-000000000003"},
            ],
            "numberOfCityStates": 4, "isOnlineMultiplayer": False, "noBarbarians": False,
        },
        "mapParameters": {
            "type": "Pangaea", "shape": "Rectangular",
            "mapSize": {"name": "Custom", "radius": 15, "width": 44, "height": 28},
            "worldWrap": True, "noNaturalWonders": False,
        },
    }
    # This fixture tests the pipeline, not the product's balance thresholds.
    bounds = dict(min_distance=0, max_distance=1000, min_luxuries=0,
                  min_unique_luxuries=0, min_land_per_player=0,
                  max_land_per_player=100000)
    async with DuelStagedGenerator(jar_path=os.environ["DUEL_TEST_JAR"]) as generator:
        for seed in range(982, 1012):
            try:
                stage = await generator.stage(config, seed=seed)
            except DuelWonderRetry:
                continue
            names = {c["civName"] for c in stage._staged["civilizations"]}
            assert {"Rome", "Egypt", "Spectator", "Barbarians"} <= names
            assert len(names - {"Rome", "Egypt", "Spectator", "Barbarians"}) == 4
            if not any(t.get("naturalWonder") in SOURCE_ORDER
                       for t in stage._staged["tileMap"]["tileList"]):
                continue
            assert all(not c.get("naturalWonders") and not c.get("exploredTiles")
                       for c in stage._staged["civilizations"])
            assert all(not t.get("civilianUnit") and not t.get("militaryUnit")
                       for t in stage._staged["tileMap"]["tileList"])
            pre = check_map(stage.checker_save, legacy_duel_wonder_ban=False, **bounds)
            assert pre.ok, pre.issues
            try:
                await stage.replace_wonders()
            except DuelWonderRetry:
                continue
            post = check_map(stage.checker_save, legacy_duel_wonder_ban=False, **bounds)
            assert post.ok, post.issues
            assert all(not c.get("naturalWonders") and not c.get("exploredTiles")
                       for c in stage._staged["civilizations"])
            final = await stage.finalize()
            assert {c["civName"] for c in final.save_dict["civilizations"]} == names
            checked = check_map(final.save_dict, **bounds)
            assert checked.ok, checked.issues
            assert not any(t.get("naturalWonder") in SOURCE_ORDER
                           for t in final.save_dict["tileMap"]["tileList"])
            assert final.game_id in gzip.decompress(base64.b64decode(final.save_text)).decode()
            assert final.game_id in gzip.decompress(base64.b64decode(final.preview_text)).decode()
            assert any(e["event"] == "final_native_validation" for e in stage.audit)
            assert any(e["event"] == "replacement_success" for e in stage.audit)
            break
        else:
            pytest.fail("No fixture seed completed native replacement")
    assert generator.root is None
