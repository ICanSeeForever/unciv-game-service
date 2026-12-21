from fastapi import APIRouter, HTTPException, Security
from app.auth import _scheme
from app.config import settings
import secrets
import asyncio
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from app.services.publication_receipt import publication_receipt

from app.services.task_manager import TaskStatus, get_task, list_tasks, update_task

router = APIRouter(prefix="/tasks", tags=["tasks"])


def _task_dict(task) -> dict:
    return {
        "id": task.id,
        "status": task.status,
        "attempt": task.attempt,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "log": task.log,
        "log_en": task.log_en,
        "result": task.result,
        "error": task.error,
        "error_en": task.error_en,
    }


@router.get("", summary="List all tasks")
async def tasks_list(status: str | None = None):
    tasks = await list_tasks()
    if status:
        tasks = [t for t in tasks if t.status == status]
    return {"count": len(tasks), "tasks": [_task_dict(t) for t in tasks]}


@router.get("/{task_id}", summary="Poll async task status and log")
async def task_status(task_id: str):
    task = await get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return _task_dict(task)


@router.get("/{task_id}/admin-log", include_in_schema=False)
async def task_admin_log(task_id: str, api_key: str | None = Security(_scheme)):
    # Internal service-to-service only. Unlike legacy task APIs this fails closed
    # even when API_KEY is unset. Core applies human admin/nonparticipant ACL.
    if not settings.api_key or not api_key or not secrets.compare_digest(api_key, settings.api_key):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
    task = await get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    # Cancellation status is immediate, but the worker still has to terminate
    # native processes and drain the final private events. Core reads this endpoint
    # once more on stop; settle first so failed/cancelled attempts are not lost.
    if task.status == TaskStatus.cancelled and task.worker and not task.worker.done():
        try:
            await asyncio.wait_for(asyncio.shield(task.worker), timeout=10)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            pass
    return JSONResponse({"task_id": task.id, "admin_log": task.admin_log},
                        headers={"Cache-Control": "private, no-store", "Vary": "X-API-Key"})


class PublicationReceiptRequest(BaseModel):
    # Bare filenames only: this endpoint must not permit local path traversal.
    game_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    host: str | None = Field(default=None, min_length=1)


@router.post("/{task_id}/publication-receipt", include_in_schema=False)
async def task_publication_receipt(
    task_id: str, body: PublicationReceiptRequest,
    api_key: str | None = Security(_scheme),
):
    # Fail closed even when authentication of legacy routes is disabled.
    if not settings.api_key or not api_key or not secrets.compare_digest(api_key, settings.api_key):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
    task = await get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    receipt = await publication_receipt(task, game_id=body.game_id, host=body.host)
    return JSONResponse({"task_id": task.id, "receipt": receipt},
                        headers={"Cache-Control": "private, no-store", "Vary": "X-API-Key"})


@router.post("/{task_id}/cancel", summary="Cancel a running task")
async def cancel_task(task_id: str):
    task = await get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.status not in (TaskStatus.pending, TaskStatus.running):
        raise HTTPException(status_code=409, detail=f"Task already in terminal state: {task.status}")
    await update_task(task, status=TaskStatus.cancelled)
    return {"ok": True, "task_id": task_id}
