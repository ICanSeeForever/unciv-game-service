import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.routers.tasks import _task_dict
from app.services.creation_summary import successful_map_summary
from app.services.task_manager import Task, TaskStatus
from tests.test_creation_staging_pipeline import harness
from app.services import creation_pipeline as pipeline


def save(wonder):
    return {'gameId': 'final-game', 'tileMap': {'tileList': [
        {'position': {'x': 3, 'y': 5}, 'naturalWonder': wonder}]}}


def final(wonder):
    doc = save(wonder)
    return SimpleNamespace(game_id='final-game', save_dict=doc,
                           save_text=json.dumps(doc), preview_text='preview')


def receipt(task, before, after):
    successful_map_summary(task, original=before, final=after,
                           game_id='final-game', seed=42)
    return task.admin_log[-1]


def test_actual_snapshot_diff_not_candidate_or_failed_attempt_logs():
    task = Task('summary', attempt=2)
    task.admin_log = [{'event': 'replacement_success', 'source': 'Uluru',
                       'target': 'Old Faithful', 'attempt': 1}]
    result = receipt(task, save('Mount Fuji'), final('Grand Mesa'))
    assert result['replacement_status'] == 'changed'
    assert result['replacements'] == [{'source': 'Mount Fuji', 'target': 'Grand Mesa', 'x': 3, 'y': 5}]
    assert result['attempt'] == 2 and result['seed'] == 42
    assert result['game_id'] == 'final-game' and len(result['snapshot_sha256']) == 64
    assert 'Uluru' not in result['ru']
    assert 'Mount Fuji → Grand Mesa' in result['ru']
    assert 'Mount Fuji → Grand Mesa' in result['en']
    assert 'Mount Fuji' not in json.dumps(_task_dict(task))


def test_none_and_callback_idempotency():
    task = Task('none', attempt=3)
    result = receipt(task, save('Grand Mesa'), final('Grand Mesa'))
    assert result['replacement_status'] == 'none'
    assert result['replacements'] == []
    assert 'Замен не было' in result['ru']
    receipt(task, save('Grand Mesa'), final('Grand Mesa'))
    assert len(task.admin_log) == 1


@pytest.mark.parametrize('before,after', [
    ({}, final('Grand Mesa')), (save('Mount Fuji'), final('Mount Fuji')),
    (save('Mount Fuji'), final('')), (save('Grand Mesa'), final('Old Faithful')),
    (save(''), SimpleNamespace(game_id='wrong', save_dict=save(''), save_text='x')),
])
def test_missing_or_inconsistent_evidence_never_claims_none(before, after):
    result = receipt(Task('unknown'), before, after)
    assert result['replacement_status'] == 'unavailable'
    assert result['replacements'] is None
    assert 'Замен не было' not in result['ru']


def test_pipeline_only_successful_attempt_and_publication(monkeypatch):
    _, session, body = harness(monkeypatch, checks=[False, True, True, True])
    session.checker_save = save('Mount Fuji')
    session.finalize = AsyncMock(return_value=final('Grand Mesa'))
    async def publish(*args):
        assert not any(e.get('event') == 'successful_map_summary' for e in task.admin_log)
        return 'final-game'
    monkeypatch.setattr(pipeline, 'publish_staged', publish)
    task = Task('retry')
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 2))
    summaries = [e for e in task.admin_log if e.get('event') == 'successful_map_summary']
    assert task.status == TaskStatus.done
    assert len(summaries) == 1 and summaries[0]['attempt'] == 2
    assert summaries[0]['replacement_status'] == 'changed'


def test_failed_publication_never_has_success_summary(monkeypatch):
    _, _, body = harness(monkeypatch)
    monkeypatch.setattr(pipeline, 'publish_staged', AsyncMock(side_effect=RuntimeError('private')))
    task = Task('failed')
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 1))
    assert task.status == TaskStatus.failed
    assert not any(e.get('event') == 'successful_map_summary' for e in task.admin_log)


def test_pipeline_none_is_explicit(monkeypatch):
    _, session, body = harness(monkeypatch)
    session.checker_save = save('Grand Mesa')
    session.finalize = AsyncMock(return_value=final('Grand Mesa'))
    monkeypatch.setattr(pipeline, 'publish_staged', AsyncMock(return_value='final-game'))
    task = Task('none')
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 1))
    assert task.status == TaskStatus.done
    result = task.admin_log[-1]
    assert result['event'] == 'successful_map_summary'
    assert result['replacement_status'] == 'none'
    assert 'Замен не было' in result['ru']


def test_exhausted_attempts_have_no_summary(monkeypatch):
    _, _, body = harness(monkeypatch, checks=[False, False])
    task = Task('exhausted')
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 2))
    assert task.status == TaskStatus.failed
    assert not any(e.get('event') == 'successful_map_summary' for e in task.admin_log)


def test_failed_provenance_never_has_success_summary(monkeypatch):
    _, session, body = harness(monkeypatch)
    session.checker_save = save('Mount Fuji')
    session.finalize = AsyncMock(return_value=final('Grand Mesa'))
    monkeypatch.setattr(pipeline, 'publish_staged', AsyncMock(return_value='final-game'))
    from app.game import engines
    def fail(*args): raise RuntimeError('metadata unavailable')
    monkeypatch.setattr(engines, 'record_engine', fail)
    task = Task('failed-metadata')
    asyncio.run(pipeline.run_duel_creation(task, body, object(), 1))
    assert task.status == TaskStatus.failed
    assert not any(e.get('event') == 'successful_map_summary' for e in task.admin_log)


def test_native_omitted_origin_position_is_not_missing_evidence():
    before = save('Mount Fuji')
    after = final('Grand Mesa')
    del before['tileMap']['tileList'][0]['position']
    del after.save_dict['tileMap']['tileList'][0]['position']
    result = receipt(Task('origin'), before, after)
    assert result['replacement_status'] == 'changed'
    assert result['replacements'][0]['x'] == result['replacements'][0]['y'] == 0
