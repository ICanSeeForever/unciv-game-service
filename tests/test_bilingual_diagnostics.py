"""Additive language contract; all launch operations are mocked."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from app.routers import games, tasks
from app.services.map_checker import check_map
from app.services.task_manager import Task, TaskStatus, update_task
from test_map_checker_duel_wonders import _save


def test_map_issues_aligned_and_legacy_unchanged():
    result = check_map(_save([("England", -2, -2), ("Egypt", 10, 0)], "El Dorado"),
                       min_distance=99, max_distance=1, min_land_per_player=999,
                       min_luxuries=2, min_unique_luxuries=1)
    assert len(result.issues) == len(result.issues_en) == 7
    assert "Суша" in result.issues[0]
    assert "Land" in result.issues_en[0]
    assert any("England (total=0, unique=0)" in x for x in result.issues_en)
    assert any("Maritime civilizations" in x for x in result.issues_en)
    assert any("El Dorado" in x for x in result.issues_en)
    assert not any(any("а" <= c <= "я" for c in x) for x in result.issues_en)
    large = check_map(_save([("Rome", 0, 0), ("Egypt", 10, 0)], None),
                      max_land_per_player=1)
    assert any(x.startswith("Land ") and " > " in x for x in large.issues_en)


@pytest.mark.parametrize("positions", [[], [("Rome", 0, 0)]])
def test_missing_starts(positions):
    r = check_map(_save(positions, None))
    assert not r.ok
    assert len(r.issues) == len(r.issues_en) == 1
    assert "positions" in r.issues_en[0]


def test_task_legacy_opaque_fallback():
    task = Task("opaque")
    task.add_log("raw exception")
    task.add_log("Привет", "Hello")
    asyncio.run(update_task(task, error="opaque error"))
    data = tasks._task_dict(task)
    assert data["log"] == ["raw exception", "Привет"]
    assert data["log_en"] == ["raw exception", "Hello"]
    assert data["error_en"] == data["error"] == "opaque error"
    asyncio.run(update_task(task, error=None))
    assert task.error_en is None


def setup_launcher(monkeypatch):
    launcher = Mock()
    for name in ("update", "clone_mod", "prepare_builtin_ruleset", "launch"):
        setattr(launcher, name, AsyncMock())
    launcher.launch.return_value = "unused"
    monkeypatch.setattr(games, "get_launcher", lambda *a: launcher)
    monkeypatch.setattr(games, "_extract_game_id", lambda _: "a" * 36)
    monkeypatch.setattr(games, "get_save_dict", AsyncMock(return_value={}))
    monkeypatch.setattr("app.game.engines.record_engine", lambda *a: None)
    return launcher


@pytest.mark.parametrize("step,body,prefix", [
    ("update", {"jar_url": "https://example.invalid/jar"}, "JAR update failed"),
    ("clone_mod", {"mod_git_url": "opaque"}, "Mod update failed"),
    ("prepare_builtin_ruleset", {"builtin_ruleset": "Мой ruleset"}, "Ruleset preparation failed"),
])
def test_setup_errors_pair_without_translating_exceptions(monkeypatch, step, body, prefix):
    launcher = setup_launcher(monkeypatch)
    getattr(launcher, step).side_effect = RuntimeError("opaque: ошибка")
    task = Task("setup")
    asyncio.run(games._run_start_game(task, games.StartGameRequest(config={}, **body)))
    assert task.status == TaskStatus.failed
    assert task.error_en == prefix + ": opaque: ошибка"
    assert len(task.log_en) == len(task.log) == 1
    assert "⬇️" in task.log_en[0]


def test_crash_retries_and_opaque_error(monkeypatch):
    launcher = setup_launcher(monkeypatch)
    launcher.launch.side_effect = RuntimeError("opaque")
    task = Task("crash")
    asyncio.run(games._run_start_game(task, games.StartGameRequest(config={}, max_attempts=2)))
    assert task.error == task.error_en == "opaque"
    assert len(task.log) == len(task.log_en) == 2
    assert "Restarting" in task.log_en[0]
    assert "Restarting" not in task.log_en[-1]


def test_map_retry_final_error_and_endpoint(monkeypatch):
    setup_launcher(monkeypatch)
    result = check_map({})
    monkeypatch.setattr(games, "check_map", lambda *a, **k: result)
    task = Task("retry")
    asyncio.run(games._run_start_game(task, games.StartGameRequest(config={}, max_attempts=2)))
    assert task.status == TaskStatus.failed
    assert len(task.log) == len(task.log_en) == 2
    assert result.issues_en[0] in task.error_en
    assert result.issues[0] in task.error
    response = asyncio.run(games.map_check("a" * 36))
    assert response["issues"] == result.issues
    assert response["issues_en"] == result.issues_en


def test_success_and_cancel_no_real_start(monkeypatch):
    launcher = setup_launcher(monkeypatch)
    task = Task("ok")
    asyncio.run(games._run_start_game(task, games.StartGameRequest(
        config={}, jar_url="opaque", builtin_ruleset="opaque", nochecks=True)))
    assert task.status == TaskStatus.done
    assert len(task.log) == len(task.log_en) == 4
    assert task.error_en is None
    launcher.launch.reset_mock()
    task = Task("cancel", status=TaskStatus.cancelled)
    asyncio.run(games._run_start_game(task, games.StartGameRequest(config={})))
    launcher.launch.assert_not_called()
