"""Mandatory replacement for NEW explicitly marked wonders-on duels.

Legacy generation stays in routers.games. No intermediate save/preview is
published, and nochecks bypasses map-quality thresholds, never this policy.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from contextlib import AsyncExitStack
import time

from app.services.map_checker import check_map
from app.services.task_manager import TaskStatus, update_task
from app.services.creation_transport import staging_engine, publish_staged
from app.services.creation_publish import CreationPublishError
from app.services.creation_summary import successful_map_summary


def policy_enabled(body) -> bool:
    return bool(body.duel_wonder_policy) and (
        (body.config.get("mapParameters") or {}).get("noNaturalWonders", False) is False)


def _thresholds(body) -> dict:
    return {key: getattr(body, key) for key in (
        "min_distance", "max_distance", "min_luxuries", "min_unique_luxuries",
        "min_land_per_player", "max_land_per_player")}


def _audit(task, event: str, ru: str, en: str, **data) -> None:
    task.add_admin_event({"event": event, "ru": "Admin log: " + ru,
                          "en": "Admin log: " + en, **data})


async def _step(task, operation, *, timeout: float = 600):
    """Bound each subprocess/transfer phase and stop it on task cancellation."""
    running = asyncio.create_task(operation)
    deadline = asyncio.get_running_loop().time() + timeout
    try:
        while not running.done():
            if task.status == TaskStatus.cancelled:
                raise asyncio.CancelledError()
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError("Creation phase deadline exceeded")
            await asyncio.wait({running}, timeout=min(0.2, remaining))
        if task.status == TaskStatus.cancelled:
            raise asyncio.CancelledError()
        return running.result()
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)


async def run_duel_creation(task, body, launcher, max_attempts: int) -> None:
    from app.services.duel_wonder_staging import (
        DuelStagedGenerator, DuelWonderConfigurationError, DuelWonderRetry,
        DuelNativeError)
    from app.game.engines import record_engine

    thresholds = _thresholds(body)
    config = deepcopy(body.config)
    try:
        async with AsyncExitStack() as contexts:
            jar_path = await _step(task, contexts.enter_async_context(staging_engine(launcher)), timeout=300)
            generator = await _step(task, contexts.enter_async_context(
                DuelStagedGenerator(jar_path=jar_path)), timeout=300)
            for attempt in range(1, max_attempts + 1):
                if task.status == TaskStatus.cancelled:
                    return
                await update_task(task, attempt=attempt)
                seed = time.time_ns() // 1_000_000 + attempt
                config.setdefault("mapParameters", {})["seed"] = seed
                _audit(task, "attempt", "Непубликуемая генерация", "Private generation",
                       seed=seed, engine_variant=body.engine_variant)
                session = None
                drained = 0

                def drain():
                    nonlocal drained
                    if session is not None:
                        for event in session.audit[drained:]:
                            task.add_admin_event({**event, "seed": seed})
                        drained = len(session.audit)

                try:
                    session = await _step(task, generator.stage(config, seed=seed))
                    drain()
                    original = deepcopy(session.checker_save)
                    if not body.nochecks:
                        checked = check_map(session.checker_save,
                                            legacy_duel_wonder_ban=False, **thresholds)
                        if not checked.ok:
                            _audit(task, "precheck_rejected", "Критерии карты не пройдены",
                                   "Map quality criteria failed",
                                   issues=checked.issues, issues_en=checked.issues_en)
                            raise DuelWonderRetry("Pre-replacement map quality failed")
                    else:
                        _audit(task, "nochecks", "Пороги пропущены; замена обязательна",
                               "Quality thresholds skipped; replacement remains mandatory")
                    await _step(task, session.replace_wonders())
                    drain()
                    if not body.nochecks:
                        checked = check_map(session.checker_save,
                                            legacy_duel_wonder_ban=False, **thresholds)
                        if not checked.ok:
                            _audit(task, "postcheck_rejected", "Карта после замен отклонена",
                                   "Post-replacement map quality failed",
                                   issues=checked.issues, issues_en=checked.issues_en)
                            raise DuelWonderRetry("Post-replacement map quality failed")
                    final = await _step(task, session.finalize())
                    drain()
                    if not body.nochecks:
                        checked = check_map(final.save_dict,
                                            legacy_duel_wonder_ban=False, **thresholds)
                        if not checked.ok:
                            _audit(task, "finalcheck_rejected", "Итоговая карта отклонена",
                                   "Final initialized map quality failed",
                                   issues=checked.issues, issues_en=checked.issues_en)
                            raise DuelWonderRetry("Final map quality failed")
                    _audit(task, "final_check", "Все итоговые проверки пройдены",
                           "All final checks passed", seed=seed)
                    if task.status == TaskStatus.cancelled:
                        return
                    # This is the ONLY publication boundary in the new path.
                    game_id = await _step(task, publish_staged(
                        launcher, str(generator.root / "engine.jar"), config, final), timeout=300)
                    record_engine(game_id, body.engine_variant)
                    successful_map_summary(task, original=original, final=final,
                                           game_id=game_id, seed=seed)
                    await update_task(task, status=TaskStatus.done,
                                      result={"game_id": game_id})
                    return
                except DuelWonderRetry as exc:
                    drain()
                    if session is None:
                        for event in getattr(exc, "audit", []):
                            task.add_admin_event({**event, "seed": seed})
                    _audit(task, "restart", "Попытка исчерпана; новая карта",
                           "Attempt exhausted; regenerate whole map", reason=str(exc))
                    task.add_log(
                        f"⚠️ Попытка #{attempt}: карта не прошла проверку."
                        + (" 🔄 Повтор..." if attempt < max_attempts else ""),
                        f"⚠️ Attempt #{attempt}: map validation failed."
                        + (" 🔄 Retrying..." if attempt < max_attempts else ""))
                finally:
                    drain()
        await update_task(
            task, status=TaskStatus.failed,
            error=f"❌ Не удалось создать игру за {max_attempts} попыток.",
            error_en=f"❌ Failed to create a game after {max_attempts} attempts.")
    except asyncio.CancelledError:
        await update_task(task, status=TaskStatus.cancelled)
    except DuelWonderConfigurationError as exc:
        _audit(task, "configuration_error", "Ошибка конфигурации замены",
               "Replacement configuration error", reason=str(exc))
        await update_task(task, status=TaskStatus.failed,
                          error="❌ Ошибка конфигурации создания игры. Обратитесь к администратору.",
                          error_en="❌ Game creation configuration error. Contact an administrator.")
    except Exception as exc:
        # Never copy native stderr, hidden wonder names/coordinates or credentials
        # into public logs/errors. Technical classification stays in private audit.
        _audit(task, "native_error", "Ошибка native staging/публикации",
               "Native staging/publication error", error_type=type(exc).__name__,
            reason=str(exc) if isinstance(exc, (DuelNativeError, CreationPublishError)) else None)
        await update_task(task, status=TaskStatus.failed,
                          error="❌ Не удалось завершить создание игры. Обратитесь к администратору.",
                          error_en="❌ Could not complete game creation. Contact an administrator.")
