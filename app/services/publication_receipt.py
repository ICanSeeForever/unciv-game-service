"""Read-only, task/attempt-bound proof of the final published map.

Evidence lives only as long as its task. Never reconstruct replacement pairs
from a published map or a previous attempt's diagnostics.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import json

from app.game.fetcher import get_save_raw
from app.game.parser import decode_save
from app.services.task_manager import TaskStatus


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _canonical(doc: dict) -> str:
    return json.dumps(doc, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)


def _decode(raw: str) -> dict:
    # Native finalization can emit JSON or gzip/base64.
    doc = json.loads(raw) if raw.lstrip().startswith("{") else decode_save(raw)
    if not isinstance(doc, dict):
        raise ValueError("Not a save object")
    return doc


@dataclass(frozen=True)
class PublicationEvidence:
    task_id: str
    attempt: int
    game_id: str
    save_text: str
    receipt_json: str


def remember_publication_evidence(task, *, final, receipt: dict) -> None:
    """Capture only the successful summary's exact artifact; never public state."""
    task.publication_evidence = None
    try:
        if (receipt["replacement_status"] not in ("changed", "none")
                or receipt["attempt"] != task.attempt
                or receipt["game_id"] != final.game_id
                or receipt["snapshot_sha256"] != _hash(final.save_text)
                or final.save_dict.get("gameId") != final.game_id
                or _canonical(_decode(final.save_text)) != _canonical(final.save_dict)):
            return
        task.publication_evidence = PublicationEvidence(
            task.id, task.attempt, final.game_id, final.save_text,
            _canonical(receipt))
    except Exception:
        # Unsupported/missing artifacts must not become "no replacements".
        return


def _unavailable(task, game_id: str, reason: str) -> dict:
    return {
        "event": "successful_map_summary", "task_id": task.id,
        "game_id": game_id, "attempt": task.attempt,
        "replacement_status": "unavailable", "replacements": None,
        "snapshot_sha256": None, "reason": reason, "label": "Admin log",
        "ru": "Admin log: Данные о заменах недоступны",
        "en": "Admin log: Replacement data unavailable",
    }


async def publication_receipt(task, *, game_id: str, host: str | None) -> dict:
    evidence = task.publication_evidence
    if (task.status != TaskStatus.done or not isinstance(evidence, PublicationEvidence)
            or evidence.task_id != task.id or evidence.attempt != task.attempt
            or not isinstance(task.result, dict)
            or task.result.get("game_id") != evidence.game_id):
        return _unavailable(task, game_id, "missing_final_evidence")
    try:
        source = json.loads(evidence.receipt_json)
        if (source["snapshot_sha256"] != _hash(evidence.save_text)
                or source["game_id"] != evidence.game_id
                or source["attempt"] != evidence.attempt
                or source["replacement_status"] not in ("changed", "none")
                or source not in task.admin_log):
            return _unavailable(task, game_id, "invalid_final_evidence")
        expected = _decode(evidence.save_text)
        if expected.get("gameId") != evidence.game_id:
            return _unavailable(task, game_id, "invalid_final_evidence")
        expected["gameId"] = game_id
        if host is not None:
            # Exactly the mutation made by core's _publish_to_external.
            # Do not remove/ignore gameParameters or other nested fields.
            expected.setdefault("gameParameters", {})["multiplayerServerUrl"] = host
        raw = await asyncio.wait_for(get_save_raw(game_id, host), timeout=45)
        actual = _decode(raw)
        if _canonical(expected) != _canonical(actual):
            return _unavailable(task, game_id, "published_save_mismatch")
        snapshot = _hash(raw)
        return {
            **source, "task_id": task.id, "game_id": game_id,
            "event_id": f"successful_map:{game_id}:{snapshot}",
            "snapshot_sha256": snapshot,
            "source_snapshot_sha256": source["snapshot_sha256"],
            "source_game_id": evidence.game_id,
        }
    except Exception:
        # Never return remote URLs, credentials, save contents or exception text.
        return _unavailable(task, game_id, "readback_unavailable")
