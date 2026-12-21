"""No real maps, server calls or notifications: staged pipeline contract tests."""
import asyncio
from contextlib import asynccontextmanager
import json
import sys
from types import ModuleType, SimpleNamespace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.routers.games import StartGameRequest
from app.services import creation_pipeline as pipeline
from app.services.map_checker import MapCheckResult
from app.services.task_manager import Task, TaskStatus


@pytest.mark.parametrize("duel,off,nochecks,enabled", [
    (True, False, False, True), (True, False, True, True),
    (True, True, False, False), (False, False, False, False),
    (False, False, True, False), (False, True, False, False)])
def test_explicit_new_duel_gate(duel, off, nochecks, enabled):
    body = StartGameRequest(config={"mapParameters": {"noNaturalWonders": off}},
                            duel_wonder_policy=duel, nochecks=nochecks)
    assert pipeline.policy_enabled(body) is enabled


class Retry(Exception): pass
class ConfigurationError(Exception): pass
class NativeError(Exception): pass


def harness(monkeypatch, *, checks=None, replace_error=None, stage_error=None):
    order = []
    session = SimpleNamespace(
        checker_save={"tileMap": {}},
        audit=[{"event": "source", "source": "Mount Fuji", "coordinates": [3, 5]}])
    final = SimpleNamespace(save_dict={"tileMap": {}}, game_id="final-game",
                            save_text="FINAL_SAVE", preview_text="FINAL_PREVIEW")
    async def replace():
        order.append("replace")
        if replace_error: raise replace_error
    async def finalize():
        order.append("finalize")
        return final
    session.replace_wonders = replace
    session.finalize = finalize
    class Generator:
        def __init__(self, **kwargs): self.root = Path("/isolated")
        async def __aenter__(self): return self
        async def __aexit__(self, *exc): order.append("cleanup")
        async def stage(self, config, *, seed):
            order.append("stage")
            if stage_error: raise stage_error
            return session
    module = ModuleType("app.services.duel_wonder_staging")
    module.DuelStagedGenerator = Generator
    module.DuelWonderRetry = Retry
    module.DuelWonderConfigurationError = ConfigurationError
    module.DuelNativeError = NativeError
    monkeypatch.setitem(sys.modules, module.__name__, module)
    @asynccontextmanager
    async def engine(launcher):
        yield "/selected/engine.jar"
    monkeypatch.setattr(pipeline, "staging_engine", engine)
    async def publish(*args):
        order.append("publish")
        assert args[-1] is final
        return final.game_id
    monkeypatch.setattr(pipeline, "publish_staged", AsyncMock(side_effect=publish))
    monkeypatch.setattr("app.game.engines.record_engine", lambda *args: order.append("provenance"))
    outcomes = iter(checks or [True, True, True])
    def checker(save, **kwargs):
        order.append("check")
        assert kwargs["legacy_duel_wonder_ban"] is False
        return MapCheckResult(next(outcomes), issues=["private detail"], issues_en=["private detail"])
    monkeypatch.setattr(pipeline, "check_map", checker)
    body = StartGameRequest(config={"mapParameters": {}}, duel_wonder_policy=True)
    return order, session, body


def test_publish_only_after_pre_post_native_final_checks(monkeypatch):
    order, session, body = harness(monkeypatch)
    task = Task("valid")
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 2))
    assert order == ["stage", "check", "replace", "check", "finalize", "check",
                     "publish", "provenance", "cleanup"]
    assert task.status == TaskStatus.done
    assert task.result == {"game_id": "final-game"}
    assert "seed" not in body.config["mapParameters"]  # caller settings immutable
    assert task.admin_log[1]["source"] == "Mount Fuji"


def test_nochecks_never_bypasses_replacement(monkeypatch):
    order, _, body = harness(monkeypatch)
    body.nochecks = True
    task = Task("nochecks")
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 2))
    assert order == ["stage", "replace", "finalize", "publish", "provenance", "cleanup"]
    assert task.status == TaskStatus.done


@pytest.mark.parametrize("checks,expected", [
    ([False, False], ["stage", "check", "stage", "check", "cleanup"]),
    ([True, False, True, False],
     ["stage", "check", "replace", "check", "stage", "check", "replace", "check", "cleanup"]),
    ([True, True, False, True, True, False],
     ["stage", "check", "replace", "check", "finalize", "check",
      "stage", "check", "replace", "check", "finalize", "check", "cleanup"]),
])
def test_bad_maps_never_publish_and_attempts_retained(monkeypatch, checks, expected):
    order, _, body = harness(monkeypatch, checks=checks)
    task = Task("bad")
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 2))
    assert order == expected
    assert task.status == TaskStatus.failed
    assert {e["attempt"] for e in task.admin_log} == {1, 2}
    public = json.dumps({"log": task.log, "error": task.error, "error_en": task.error_en})
    assert "Mount Fuji" not in public and "private detail" not in public


def test_exhausted_candidates_restart_whole_map(monkeypatch):
    order, _, body = harness(monkeypatch, checks=[True, True],
                             replace_error=Retry("Mount Fuji at 3,5 exhausted"))
    task = Task("exhaust")
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 2))
    assert order == ["stage", "check", "replace", "stage", "check", "replace", "cleanup"]
    assert task.status == TaskStatus.failed
    assert "Mount Fuji" not in str(task.log) + str(task.error)


def test_json_errors_fail_once_not_retry(monkeypatch):
    order, _, body = harness(monkeypatch,
                             stage_error=ConfigurationError("Unknown wonder"))
    task = Task("configuration")
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 30))
    assert order == ["stage", "cleanup"]
    assert task.status == TaskStatus.failed
    assert task.admin_log[-1]["event"] == "configuration_error"
    assert "Unknown wonder" not in task.error


def test_native_errors_fail_closed_not_legacy_fallback(monkeypatch):
    order, _, body = harness(monkeypatch, stage_error=NativeError("secret"))
    task = Task("native")
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 30))
    assert order == ["stage", "cleanup"]
    assert task.status == TaskStatus.failed
    assert "secret" not in task.error


def test_cancel_before_start_never_stages(monkeypatch):
    order, _, body = harness(monkeypatch)
    task = Task("cancel", status=TaskStatus.cancelled)
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 30))
    assert order == []  # cancellation precedes even engine preparation
    assert task.status == TaskStatus.cancelled


def test_cancel_running_operation_awaits_cleanup():
    async def scenario():
        task = Task("cancel-running")
        cleaned = []
        async def operation():
            try:
                task.status = TaskStatus.cancelled
                await asyncio.sleep(10)
            finally:
                cleaned.append(True)
        with pytest.raises(asyncio.CancelledError):
            await pipeline._step(task, operation())
        assert cleaned == [True]
    asyncio.run(scenario())
