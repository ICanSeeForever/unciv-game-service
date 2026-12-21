"""Only mocked/local temporary readback; never touches a real game."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI

from app.game.parser import encode_save
from app.routers import tasks
from app.services import publication_receipt as service
from app.services.creation_summary import successful_map_summary
from app.services.task_manager import Task, TaskStatus


def make_task(*, changed=True):
    before = {
        "gameId": "source-game", "turns": 0,
        "gameParameters": {"multiplayerServerUrl": "https://local.test", "players": []},
        "tileMap": {"tileList": [{"position": {"x": 1, "y": 2},
                                 "terrain": "Grassland",
                                 "naturalWonder": "Mount Fuji" if changed else "Grand Mesa"}]},
    }
    after = deepcopy(before)
    after["tileMap"]["tileList"][0]["naturalWonder"] = "Grand Mesa"
    raw = encode_save(after)
    task = Task("task-1", attempt=2, status=TaskStatus.done,
                result={"game_id": "source-game"})
    successful_map_summary(task, original=before,
                           final=SimpleNamespace(game_id="source-game", save_dict=after,
                                                 save_text=raw),
                           game_id="source-game", seed=17)
    assert task.publication_evidence is not None
    return task, after


def read(task, game_id="source-game", host=None):
    return asyncio.run(service.publication_receipt(task, game_id=game_id, host=host))


@pytest.mark.parametrize("game_id,host", [
    ("source-game", None), ("new-game", None),
    ("source-game", "https://external.test"),
    ("new-game", "https://external.test"),
])
@pytest.mark.parametrize("changed", [True, False])
def test_exact_published_readback(monkeypatch, game_id, host, changed):
    task, doc = make_task(changed=changed)
    original_audit = deepcopy(task.admin_log)
    doc["gameId"] = game_id
    if host:
        doc["gameParameters"]["multiplayerServerUrl"] = host
    raw = encode_save(doc)
    fetch = AsyncMock(return_value=raw)
    monkeypatch.setattr(service, "get_save_raw", fetch)
    result = read(task, game_id, host)
    assert result["replacement_status"] == ("changed" if changed else "none")
    assert result["replacements"] == original_audit[-1]["replacements"]
    assert result["task_id"] == task.id and result["attempt"] == 2
    assert result["game_id"] == game_id
    assert result["snapshot_sha256"] == hashlib.sha256(raw.encode()).hexdigest()
    assert result["source_snapshot_sha256"] == original_audit[-1]["snapshot_sha256"]
    fetch.assert_awaited_once_with(game_id, host)
    assert task.admin_log == original_audit
    assert "replacements" not in json.dumps(tasks._task_dict(task))
    assert "publication_evidence" not in tasks._task_dict(task)


@pytest.mark.parametrize("mutation", [
    "tiles", "turn", "players", "other_host", "unsolicited_host",
    "top_level_host", "wrong_id", "bool_turn", "drop_field",
])
def test_rejects_all_unintended_changes(monkeypatch, mutation):
    task, doc = make_task()
    host = None
    if mutation == "tiles":
        doc["tileMap"]["tileList"][0]["terrain"] = "Desert"
    elif mutation == "turn":
        doc["turns"] = 1
    elif mutation == "players":
        doc["gameParameters"]["players"] = ["intruder"]
    elif mutation == "other_host":
        host = "https://expected.test"
        doc["gameParameters"]["multiplayerServerUrl"] = "https://wrong.test"
    elif mutation == "unsolicited_host":
        doc["gameParameters"]["multiplayerServerUrl"] = "https://wrong.test"
    elif mutation == "top_level_host":
        host = "https://expected.test"
        doc["gameParameters"]["multiplayerServerUrl"] = host
        doc["multiplayerServerUrl"] = host
    elif mutation == "wrong_id":
        doc["gameId"] = "wrong-game"
    elif mutation == "bool_turn":
        doc["turns"] = False
    elif mutation == "drop_field":
        del doc["turns"]
    monkeypatch.setattr(service, "get_save_raw", AsyncMock(return_value=encode_save(doc)))
    result = read(task, host=host)
    assert result["replacement_status"] == "unavailable"
    assert result["replacements"] is None
    assert result["snapshot_sha256"] is None


@pytest.mark.parametrize("mutation", [
    "missing", "attempt", "task", "failed", "result", "artifact", "audit", "receipt",
])
def test_missing_or_unbound_final_evidence_never_fetches(monkeypatch, mutation):
    task, _ = make_task()
    if mutation == "missing":
        task.publication_evidence = None
    elif mutation == "attempt":
        task.attempt += 1
    elif mutation == "task":
        task.id = "different-task"
    elif mutation == "failed":
        task.status = TaskStatus.failed
    elif mutation == "result":
        task.result = {"game_id": "another-game"}
    elif mutation == "artifact":
        task.publication_evidence = replace(task.publication_evidence, save_text="corrupt")
    elif mutation == "audit":
        task.admin_log = []
    elif mutation == "receipt":
        task.publication_evidence = replace(task.publication_evidence, receipt_json="{}")
    fetch = AsyncMock()
    monkeypatch.setattr(service, "get_save_raw", fetch)
    result = read(task)
    assert result["replacement_status"] == "unavailable"
    assert result["replacements"] is None
    fetch.assert_not_awaited()


def test_readback_failure_has_no_sensitive_error(monkeypatch):
    task, _ = make_task()
    monkeypatch.setattr(service, "get_save_raw",
                        AsyncMock(side_effect=RuntimeError("secret-url-and-map")))
    result = read(task)
    assert result["replacement_status"] == "unavailable"
    assert "secret" not in json.dumps(result)


def test_native_plain_json_evidence(monkeypatch):
    task, doc = make_task()
    raw = json.dumps(doc)
    # A new successful task whose native payload is plain JSON.
    task.admin_log.clear()
    successful_map_summary(task, original=doc,
                           final=SimpleNamespace(game_id="source-game", save_dict=doc,
                                                 save_text=raw),
                           game_id="source-game", seed=18)
    monkeypatch.setattr(service, "get_save_raw", AsyncMock(return_value=encode_save(doc)))
    assert read(task)["replacement_status"] == "none"


def test_inconsistent_serialized_final_is_not_proof():
    task, doc = make_task()
    wrong = deepcopy(doc)
    wrong["turns"] = 50
    service.remember_publication_evidence(
        task, final=SimpleNamespace(game_id="source-game", save_dict=wrong,
                                    save_text=task.publication_evidence.save_text),
        receipt=task.admin_log[-1])
    assert task.publication_evidence is None


@pytest.mark.parametrize("configured,supplied", [
    ("", None), ("", "key"), ("key", None), ("key", "wrong"), ("key", "key"),
])
def test_http_auth_contract_and_private_response(monkeypatch, configured, supplied):
    task, doc = make_task()
    monkeypatch.setattr(tasks, "settings", SimpleNamespace(api_key=configured))
    lookup = AsyncMock(return_value=task)
    monkeypatch.setattr(tasks, "get_task", lookup)
    fetch = AsyncMock(return_value=encode_save(doc))
    monkeypatch.setattr(service, "get_save_raw", fetch)
    app = FastAPI()
    app.include_router(tasks.router)

    async def request():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            return await client.post("/tasks/task-1/publication-receipt",
                                     json={"game_id": "source-game", "host": None},
                                     headers={"X-API-Key": supplied} if supplied else {})
    response = asyncio.run(request())
    if not configured or supplied != configured:
        assert response.status_code == 401
        lookup.assert_not_awaited()
        fetch.assert_not_awaited()
    else:
        assert response.status_code == 200
        assert response.json()["task_id"] == task.id
        assert response.json()["receipt"]["replacement_status"] == "changed"
        assert response.headers["cache-control"] == "private, no-store"
    assert "publication-receipt" not in json.dumps(app.openapi())


def test_missing_task_and_path_traversal(monkeypatch):
    monkeypatch.setattr(tasks, "settings", SimpleNamespace(api_key="key"))
    monkeypatch.setattr(tasks, "get_task", AsyncMock(return_value=None))
    app = FastAPI()
    app.include_router(tasks.router)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test",
                                     headers={"X-API-Key": "key"}) as client:
            missing = await client.post("/tasks/missing/publication-receipt",
                                        json={"game_id": "source-game"})
            traversal = await client.post("/tasks/missing/publication-receipt",
                                          json={"game_id": "../config"})
            assert missing.status_code == 404
            assert traversal.status_code == 422
    asyncio.run(scenario())


def test_temporary_local_readback_is_read_only(monkeypatch, tmp_path):
    from app.game import fetcher
    task, doc = make_task()
    directory = tmp_path / "MultiplayerFiles"
    directory.mkdir()
    path = directory / "source-game"
    path.write_text(encode_save(doc))
    monkeypatch.setattr(fetcher.settings, "civ_path", str(tmp_path))
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in directory.iterdir()}
    assert read(task)["replacement_status"] == "changed"
    after = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in directory.iterdir()}
    assert after == before
