"""Private generation diagnostics never enter ordinary API serializers."""
import asyncio
import json
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.routers import tasks
from app.services.task_manager import Task


def test_audit_excluded_from_all_ordinary_task_responses(monkeypatch):
    task = Task("opaque", attempt=2)
    task.add_admin_event({"source": "Mount Fuji", "coordinates": [12, 34]})
    assert task.admin_log[0]["attempt"] == 2
    assert "Mount Fuji" not in json.dumps(tasks._task_dict(task))
    async def get(_): return task
    async def listing(): return [task]
    monkeypatch.setattr(tasks, "get_task", get)
    monkeypatch.setattr(tasks, "list_tasks", listing)
    assert "Mount Fuji" not in json.dumps(asyncio.run(tasks.task_status("opaque")))
    assert "Mount Fuji" not in json.dumps(asyncio.run(tasks.tasks_list()))


@pytest.mark.parametrize("configured,supplied", [("", None), ("", ""), ("key", None), ("key", "wrong")])
def test_internal_audit_fails_closed(monkeypatch, configured, supplied):
    monkeypatch.setattr(tasks, "settings", SimpleNamespace(api_key=configured))
    with pytest.raises(HTTPException) as exc:
        asyncio.run(tasks.task_admin_log("opaque", supplied))
    assert exc.value.status_code == 401


def test_internal_audit_requires_service_key(monkeypatch):
    task = Task("opaque", attempt=3)
    task.add_admin_event({"event": "rejected"})
    async def get(_): return task
    monkeypatch.setattr(tasks, "get_task", get)
    monkeypatch.setattr(tasks, "settings", SimpleNamespace(api_key="internal-only"))
    response = asyncio.run(tasks.task_admin_log("opaque", "internal-only"))
    assert json.loads(response.body) == {"task_id": "opaque", "admin_log": task.admin_log}
    assert response.headers["cache-control"] == "private, no-store"


def test_cancelled_audit_waits_for_worker_final_events(monkeypatch):
    async def scenario():
        task = Task('cancelled')
        from app.services.task_manager import TaskStatus
        task.status = TaskStatus.cancelled
        async def finish():
            await asyncio.sleep(0.01)
            task.add_admin_event({'event': 'last_cancelled_attempt'})
        task.worker = asyncio.create_task(finish())
        async def get(_): return task
        monkeypatch.setattr(tasks, 'get_task', get)
        monkeypatch.setattr(tasks, 'settings', SimpleNamespace(api_key='internal-only'))
        response = await tasks.task_admin_log('cancelled', 'internal-only')
        assert json.loads(response.body)['admin_log'][-1]['event'] == 'last_cancelled_attempt'
        assert task.worker.done()
    asyncio.run(scenario())
