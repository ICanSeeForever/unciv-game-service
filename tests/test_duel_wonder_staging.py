import asyncio
import copy
import json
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
