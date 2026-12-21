import asyncio
import copy
import io
import json
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from starlette.requests import Request
from app.services import replay_artifacts as ra
from app.game import native_stats as n
from app.routers import spectator as s


def run(coro):
    return asyncio.run(coro)


def test_progressive_singleflight_early_core_cancellation_and_restart(tmp_path):
    cache = ra.ArtifactCache(str(tmp_path), 4096, 65536)
    staged = ra.StagedArtifacts(cache)
    started, release = threading.Event(), threading.Event()
    calls = []
    def build(publish):
        calls.append(1)
        publish({'nativeStatus': 'ready', 'detailsStatus': 'pending', 'x': []})
        started.set()
        assert release.wait(3)
        return {'nativeStatus': 'ready', 'detailsStatus': 'ready', 'x': [1]}
    async def work():
        a = asyncio.create_task(staged.get('s:r', 'core', build))
        b = asyncio.create_task(staged.get('s:r', 'details', build))
        c = asyncio.create_task(staged.get('s:r', 'details', build))
        core = await asyncio.wait_for(a, 2)
        assert started.is_set() and not release.is_set()
        assert core['detailsStatus'] == 'pending' and not b.done()
        core['x'].append('private')
        b.cancel()
        with pytest.raises(asyncio.CancelledError):
            await b
        assert ra.native_lane.pending == 1
        release.set()
        full = await c
        assert full['x'] == [1] and len(calls) == 1
        assert not staged.flights
        restarted = ra.StagedArtifacts(ra.ArtifactCache(str(tmp_path), 0, 65536))
        assert await restarted.get('s:r', 'details', lambda p: pytest.fail('cache')) == full
        assert (await restarted.get('s:r', 'core', lambda p: pytest.fail('cache')))['x'] == []
    run(work())


def test_details_error_preserves_core_and_retries(tmp_path):
    staged = ra.StagedArtifacts(ra.ArtifactCache(str(tmp_path), 4096, 65536))
    def bad(publish):
        publish({'nativeStatus': 'ready', 'detailsStatus': 'pending'})
        raise ValueError('detail failure')
    async def work():
        core, detail = await asyncio.gather(staged.get('x', 'core', bad),
                                            staged.get('x', 'details', bad),
                                            return_exceptions=True)
        assert core['nativeStatus'] == 'ready'
        assert isinstance(detail, ValueError)
        assert await staged.get('x', 'core', lambda p: pytest.fail('core retained')) == core
        def good(publish):
            publish(core)
            return {'nativeStatus': 'ready', 'detailsStatus': 'ready'}
        assert (await staged.get('x', 'details', good))['detailsStatus'] == 'ready'
    run(work())


def test_staged_capacity_and_revision(monkeypatch):
    monkeypatch.setattr(ra.settings, 'replay_queue_size', 1)
    staged = ra.StagedArtifacts(ra.ArtifactCache())
    release = threading.Event()
    def build(publish):
        publish({'nativeStatus': 'ready'})
        release.wait(3)
        return {'nativeStatus': 'ready'}
    async def work():
        await staged.get('snapshot:revision1', 'core', build)
        try:
            with pytest.raises(ra.Busy):
                await staged.get('snapshot:revision2', 'core', build)
        finally:
            release.set()
        await staged.get('snapshot:revision1', 'details', build)
    run(work())


def test_native_packets_single_input_and_composition(monkeypatch):
    core = {'A': {'gold': 3, 'cities': {'0,0': {'growth': 2}}}}
    details = {'A': {'ranking': {'Score': 4}, 'cities': {'0,0': {'productionCatalog': []}}}}
    lines = iter(['log', 'STATS_CORE='+json.dumps(core), 'STATS_DETAILS='+json.dumps(details)])
    daemon = Mock(stdin=io.StringIO())
    monkeypatch.setattr(n, '_daemon', daemon)
    monkeypatch.setattr(n, '_daemon_alive', lambda: True)
    monkeypatch.setattr(n, '_q_get', lambda _: next(lines))
    seen = []
    result = n._compute_via_daemon(Path('/tmp/snapshot.txt'), seen.append)
    assert daemon.stdin.getvalue() == '__STAGED__\t/tmp/snapshot.txt\n'
    assert seen == [core]
    assert n.project_native_core(result) == core
    assert result['A']['cities']['0,0']['productionCatalog'] == []
    assert 'productionCatalog' not in seen[0]['A']['cities']['0,0']


@pytest.mark.parametrize('tail', [None, 'STATS_ERROR=detail failed', 'STATS_DETAILS=broken'])
def test_native_detail_error_never_reloads(monkeypatch, tail):
    daemon = Mock(stdin=io.StringIO())
    lines = iter(['STATS_CORE={}', tail])
    monkeypatch.setattr(n, '_daemon', daemon)
    monkeypatch.setattr(n, '_daemon_alive', lambda: True)
    monkeypatch.setattr(n, '_q_get', lambda _: next(lines))
    kill = Mock()
    monkeypatch.setattr(n, '_kill_daemon', kill)
    seen = []
    result = n._compute_via_daemon(Path('/tmp/snapshot.txt'), seen.append)
    assert seen == [{}] and result in (None, n._ENGINE_ERROR)
    assert daemon.stdin.getvalue().count('__STAGED__') == 1


def test_staged_api_guards_and_exact_core(monkeypatch, tmp_path):
    monkeypatch.setattr(s, 'engine_revision', lambda *a: 'revision')
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {})
    monkeypatch.setattr(s, 'staged_artifacts', ra.StagedArtifacts(ra.ArtifactCache(str(tmp_path), 99999, 999999)))
    calls = []
    core = {'A': {'gold': 7, 'science': 8, 'culture': 9, 'faith': 2, 'happiness': 3,
                  'visibleTiles': ['0.0,0.0'], 'cities': {}}}
    full = n.compose_native(core, {'A': {'cities': {}, 'techTurns': {'Test': 3}, 'ranking': {'Score': 5}}})
    def compute(save, on_core=None):
        calls.append(1)
        assert on_core is not None
        on_core(copy.deepcopy(core))
        return copy.deepcopy(full)
    monkeypatch.setattr(s, 'compute_income_native', compute)
    save = {'turns': 1, 'civilizations': [{'civName': 'A'}]}
    async def work():
        for kwargs in ({'snapshot_id': 'old'}, {'artifact_revision': 'old'}):
            with pytest.raises(HTTPException) as exc:
                await s._artifact_state(save, 'id', part='core', **kwargs)
            assert exc.value.status_code == 409
        a, b = await asyncio.gather(s._artifact_state(save, 'id', part='core'),
                                    s._artifact_state(save, 'id', part='details'))
        assert a['nativeStatus'] == b['nativeStatus'] == 'ready'
        assert a['detailsStatus'] == 'pending' and b['detailsStatus'] == 'ready'
        assert a['snapshotId'] == b['snapshotId'] and a['artifactRevision'] == b['artifactRevision']
        assert a['civStats']['A']['income']['gold'] == 7
        assert 'ranking' not in a['civStats']['A']
        assert b['civStats']['A']['ranking'] == {'Score': 5}
        assert len(calls) == 1
    run(work())


@pytest.mark.parametrize('part', ['core', 'details'])
@pytest.mark.parametrize('turn', ['current', '1'])
def test_acl_before_cache_or_selector(monkeypatch, part, turn):
    monkeypatch.setattr(s, '_spectate_allowed', lambda *a: False)
    monkeypatch.setattr(s, '_backup_folder', lambda *a: pytest.fail('must authorize first'))
    with pytest.raises(HTTPException) as exc:
        run(s.game_state('private', Request({'type':'http', 'headers':[]}), turn=turn, part=part))
    assert exc.value.status_code == 403


def test_cached_core_survives_active_failing_details_retry(tmp_path):
    staged = ra.StagedArtifacts(ra.ArtifactCache(str(tmp_path), 4096, 65536))
    core = {'nativeStatus': 'ready', 'detailsStatus': 'pending'}
    def bad(publish):
        publish(core)
        raise ValueError('first details failure')
    started, release = threading.Event(), threading.Event()
    def retry(publish):
        started.set()
        release.wait(3)
        raise ValueError('retry before core')
    async def work():
        with pytest.raises(ValueError):
            await staged.get('x', 'details', bad)
        task = asyncio.create_task(staged.get('x', 'details', retry))
        while not started.is_set():
            await asyncio.sleep(.001)
        try:
            assert await asyncio.wait_for(staged.get('x', 'core', retry), .5) == core
        finally:
            release.set()
        with pytest.raises(ValueError):
            await task
        assert await staged.get('x', 'core', retry) == core
    run(work())


def test_native_cached_full_publishes_core_without_another_load(monkeypatch, tmp_path):
    import gzip
    from app.game.parser import encode_save, save_identity
    full = {'A': {'gold': 3, 'cities': {'0,0': {'growth': 2, 'productionCatalog': []}},
                  'techTurns': {'Pottery': 1}}}
    save = {'turns': 1}
    monkeypatch.setattr(n, '_invalidate_if_jar_changed', lambda: None)
    monkeypatch.setattr(n, '_invalidate_if_mod_changed', lambda: None)
    monkeypatch.setattr(n, '_prepare', lambda: True)
    monkeypatch.setattr(ra, 'engine_revision', lambda *a: 'revision')
    monkeypatch.setattr(n, '_rules_revision', 'revision')
    monkeypatch.setattr(n, '_cache', __import__('collections').OrderedDict({
        'revision'+save_identity(save): gzip.compress(json.dumps(full).encode())}))
    monkeypatch.setattr(n, '_compute_via_daemon', lambda *a: pytest.fail('must not reload'))
    seen = []
    assert n._compute_income_native(encode_save(save), seen.append) == full
    assert seen == [n.project_native_core(full)]


def test_staged_failure_never_oneshot_fallback(monkeypatch, tmp_path):
    from app.game.parser import encode_save
    monkeypatch.setattr(n, '_invalidate_if_jar_changed', lambda: None)
    monkeypatch.setattr(n, '_invalidate_if_mod_changed', lambda: None)
    monkeypatch.setattr(n, '_prepare', lambda: True)
    monkeypatch.setattr(ra, 'engine_revision', lambda *a: 'revision')
    monkeypatch.setattr(n, '_rules_revision', 'revision')
    monkeypatch.setattr(n, '_ENGINE_DIR', tmp_path)
    monkeypatch.setattr(n, '_cache', {})
    monkeypatch.setattr(n, '_compute_via_daemon', lambda *a: None)
    monkeypatch.setattr(n, '_compute_via_oneshot', lambda *a: pytest.fail('second load'))
    assert n._compute_income_native(encode_save({'turns': 1}), lambda c: None) is None
    assert not list(tmp_path.iterdir())


def test_legacy_full_reuses_staged_state_without_extra_metadata(monkeypatch, tmp_path):
    cache = ra.ArtifactCache(str(tmp_path), 99999, 999999)
    monkeypatch.setattr(s, 'artifacts', cache)
    monkeypatch.setattr(s, 'staged_artifacts', ra.StagedArtifacts(cache))
    monkeypatch.setattr(s, 'engine_revision', lambda *a: 'revision')
    monkeypatch.setattr(s, '_remap_speed_for_engine', lambda save: None)
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {})
    def compute(save, on_core=None):
        assert on_core is not None, 'full must reuse state cache'
        on_core({})
        return {}
    monkeypatch.setattr(s, 'compute_income_native', compute)
    async def work():
        details = await s._artifact_state({'turns': 1}, 'game', part='details')
        full = await s._artifact_state({'turns': 1}, 'game', part='full')
        assert details.pop('detailsStatus') == 'ready'
        assert full == details
    run(work())


def test_core_miss_reuses_persistent_legacy_full(tmp_path):
    import hashlib
    cache = ra.ArtifactCache(str(tmp_path), 0, 65536)
    cache._write(hashlib.sha256(b'x:full').hexdigest(),
                 {'nativeStatus': 'ready', 'data': 'legacy full'})
    async def work():
        core = await ra.StagedArtifacts(cache).get('x', 'core', lambda p: pytest.fail('must reuse full'))
        assert core == {'nativeStatus': 'ready', 'detailsStatus': 'ready', 'data': 'legacy full'}
    run(work())
