"""Exact installed-JAR replay regression; temporary saves, no publication.

REPLAY_TEST_JARS=/path/official.jar:/path/custom.jar pytest -q -s <this file>
"""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess

import pytest
from app.services.duel_wonder_staging import DuelStagedGenerator
from app.services.duel_wonder_policy import DuelWonderRetry

JARS = [p for p in os.environ.get("REPLAY_TEST_JARS", "").split(os.pathsep) if p]
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.skipif(not JARS, reason="opt-in exact installed JAR regression")
@pytest.mark.parametrize("jar", JARS or ["unconfigured"])
def test_real_engine_building_classification_and_staged_replay(jar):
    config = {
        "gameParameters": {
            "difficulty": "Prince", "speed": "Standard",
            "baseRuleset": "Civ V - Gods & Kings", "numberOfCityStates": 0,
            "isOnlineMultiplayer": False, "noBarbarians": False,
            "players": [
                {"chosenCiv": "Rome", "playerType": "Human", "playerId": "00000000-0000-0000-0000-000000000001"},
                {"chosenCiv": "Egypt", "playerType": "Human", "playerId": "00000000-0000-0000-0000-000000000002"},
                {"chosenCiv": "Spectator", "playerType": "Human", "playerId": "00000000-0000-0000-0000-000000000003"},
            ],
        },
        "mapParameters": {"type": "Pangaea", "shape": "Rectangular",
            "mapSize": {"name": "Custom", "radius": 15, "width": 44, "height": 28},
            "worldWrap": True, "noNaturalWonders": False},
    }

    async def scenario():
        async with DuelStagedGenerator(jar_path=jar) as generator:
            for seed in range(982, 1012):
                stage = await generator.stage(config, seed=seed)
                try:
                    original = deepcopy(stage.checker_save)
                    await stage.replace_wonders()
                    final = await stage.finalize()
                except DuelWonderRetry:
                    continue
                break
            else:
                pytest.fail("No valid bounded native fixture")
            from app.services.creation_summary import successful_map_summary
            from app.services.task_manager import Task
            task = Task('native-final-summary', attempt=1)
            successful_map_summary(task, original=original, final=final,
                                   game_id=final.game_id, seed=seed)
            summary = task.admin_log[-1]
            assert summary['replacement_status'] in ('changed', 'none')
            committed = [e for e in stage.audit if e['event'] == 'replacement_success']
            assert len(summary['replacements']) == len(committed)
            assert {(e['source'], e['target'], e['x'], e['y']) for e in committed} == {
                (e['source'], e['target'], e['x'], e['y']) for e in summary['replacements']}
            root = generator.root
            save = root / "synthetic-save.txt"
            save.write_text(final.save_text)
            cp = str(root / "engine.jar") + os.pathsep + str(root / "classes")
            sources = [ROOT / "app/game/native_engine" / (name + ".java")
                       for name in ("StatDumper", "StatDaemon")]
            sources += [ROOT / "tests/native/BuildingApiSmoke.java"]
            proc = subprocess.run(["javac", "-cp", cp, "-d", str(root / "classes"),
                                   *map(str, sources)], capture_output=True, text=True, timeout=120)
            assert proc.returncode == 0, proc.stderr
            proc = subprocess.run(["java", "-cp", cp, "BuildingApiSmoke", str(save)],
                                  cwd=root, capture_output=True, text=True, timeout=120)
            assert proc.returncode == 0, proc.stdout + proc.stderr
            assert "BUILDING_API_SMOKE_OK" in proc.stdout
            print(Path(jar).name, proc.stdout.strip())
            proc = subprocess.run(["java", "-cp", cp, "StatDaemon"], cwd=root,
                                  input="__STAGED__\t"+str(save)+"\n__QUIT__\n",
                                  capture_output=True, text=True, timeout=120)
            assert proc.returncode == 0, proc.stdout + proc.stderr
            assert "STATS_ERROR=" not in proc.stdout
            packets = {line.split("=", 1)[0]: json.loads(line.split("=", 1)[1])
                       for line in proc.stdout.splitlines()
                       if line.startswith(("STATS_CORE=", "STATS_DETAILS="))}
            assert set(packets) == {"STATS_CORE", "STATS_DETAILS"}
            assert save.read_text() == final.save_text, "reader changed encoded save"
    asyncio.run(scenario())
