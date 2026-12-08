import asyncio
import base64
import gzip
import json
from pathlib import Path
import threading
import time
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Response
from starlette.requests import Request
from app.game.parser import encode_save, decode_save, save_identity
from app.services import replay_artifacts as ra
from app.routers import spectator as s


def run(coro):
    return asyncio.run(coro)


def test_content_identity():
    a = {'turns': 5, 'gameId': 'one', 'nested': {'b': 1, 'a': 2}}
    b = {'nested': {'a': 2, 'b': 1}, 'gameId': 'one', 'turns': 5}
    assert encode_save(a) == encode_save(b)
    old = base64.b64encode(gzip.compress(json.dumps(a).encode(), mtime=123)).decode()
    assert save_identity(decode_save(old)) == save_identity(a) == save_identity(b)
    assert save_identity(a) != save_identity({**a, 'gameId': 'reset'})


def test_singleflight_ten_and_restart(tmp_path):
    cache = ra.ArtifactCache(str(tmp_path), 1024, 4096)
    calls = []
    def build():
        calls.append(1)
        time.sleep(.04)
        return {'nativeStatus': 'ready', 'data': 'result'}
    async def work():
        values = await asyncio.gather(*(cache.get('one', build) for _ in range(10)))
        assert len(calls) == 1
        values[0]['data'] = 'personalized'
        assert values[1]['data'] == 'result'
        restarted = ra.ArtifactCache(str(tmp_path), 0, 4096)
        assert (await restarted.get('one', lambda: pytest.fail('must survive restart')))['data'] == 'result'
    run(work())


def test_error_retry_and_unavailable_not_cached(tmp_path):
    cache = ra.ArtifactCache(str(tmp_path), 1024, 4096)
    async def work():
        def bad():
            raise ValueError('native failed')
        with pytest.raises(ValueError):
            await cache.get('one', bad)
        assert await cache.get('one', lambda: {'nativeStatus': 'unavailable'}) == {'nativeStatus':'unavailable'}
        assert not list(tmp_path.iterdir())
        assert await cache.get('one', lambda: {'nativeStatus': 'ready'}) == {'nativeStatus':'ready'}
        assert cache.misses == 3
    run(work())


def test_quota_corruption_and_revision(tmp_path):
    cache = ra.ArtifactCache(str(tmp_path), 100, 160)
    async def work():
        for i in range(50):
            await cache.get(str(i), lambda: {'value': str(i) * 5})
            assert cache.size <= 100
            assert sum(p.stat().st_size for p in tmp_path.glob('*.json.gz')) <= 160
        await cache.get('schema-1', lambda: {'v':1})
        assert await cache.get('schema-2', lambda: {'v':2}) == {'v':2}
        cache.memory.clear(); cache.size = 0
        for path in tmp_path.glob('*.json.gz'):
            path.write_bytes(b'broken')
        assert await cache.get('schema-2', lambda: {'v':3}) == {'v':3}
    run(work())


def test_cancellation_keeps_slot_and_does_not_cancel_shared_job():
    lane = ra.Lane(workers=1, capacity=1)
    started, release = threading.Event(), threading.Event()
    def blocking():
        started.set()
        release.wait(2)
        return {'ok': True}
    async def work():
        cache = ra.ArtifactCache()
        first = asyncio.create_task(cache.get('one', blocking, lane))
        while not started.is_set():
            await asyncio.sleep(.005)
        second = asyncio.create_task(cache.get('one', blocking, lane))
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        with pytest.raises(ra.Busy):
            await lane.run(lambda: None)
        # Other lane (scene / archive / health event loop) remains responsive.
        assert await ra.io_lane.run(lambda: 42) == 42
        release.set()
        assert await second == {'ok':True}
        await asyncio.sleep(0)
        assert lane.pending == 0
    try:
        run(work())
    finally:
        release.set()
        lane.executor.shutdown()


def test_ruleset_jar_schema_invalidation(tmp_path, monkeypatch):
    from app.game import native_stats as ns
    source = tmp_path / 'source'
    rules = source / 'mods' / 'RekMOD' / 'jsons'
    rules.mkdir(parents=True)
    table = rules / 'Nations.json'; table.write_text('[]')
    jar = tmp_path / 'Unciv.jar'; jar.write_bytes(b'one')
    monkeypatch.setattr(ns, '_SRC_DIR', source)
    monkeypatch.setattr(ns, '_ENGINE_DIR', tmp_path / 'engine')
    monkeypatch.setattr(ns, '_JAR', str(jar))
    monkeypatch.setattr(ns, '_live_mod_dir', lambda name: None)
    first = ra.engine_revision()
    table.write_text('[1]')
    second = ra.engine_revision(); assert first != second
    jar.write_bytes(b'two')
    third = ra.engine_revision(); assert third != second
    monkeypatch.setattr(ra, 'SCHEMA', 'next')
    assert ra.engine_revision() != third


def test_scene_full_identity_personalization_and_no_native_in_scene(monkeypatch, tmp_path):
    cache = ra.ArtifactCache(str(tmp_path), 4096, 4096)
    monkeypatch.setattr(s, 'artifacts', cache)
    monkeypatch.setattr(s, 'engine_revision', lambda: 'engine-v1')
    native = []
    monkeypatch.setattr(s, 'compute_income_native', lambda raw: native.append(raw) or {})
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {'id': 'first-name'})
    save = {'turns': 1, 'gameParameters': {}, 'civilizations': [
        {'civName':'Rome', 'playerId':'id', 'playerType':'Human'}]}
    async def work():
        scene = await s._artifact_state(save, 'game', part='scene', expose=True)
        assert not native and scene['nativeStatus'] == 'pending'
        assert scene['civStats']['Rome']['playerId'] == 'id'
        full = await s._artifact_state(save, 'game', snapshot_id=scene['snapshotId'])
        assert full['snapshotId'] == scene['snapshotId'] and full['nativeStatus'] == 'ready'
        assert len(native) == 1
        monkeypatch.setattr(s, '_player_id_to_name', lambda: {'id': 'new-name'})
        again = await s._artifact_state(save, 'other-selector')
        assert again['civStats']['Rome']['player'] == 'new-name'
        assert 'playerId' not in again['civStats']['Rome']
        assert len(native) == 1 and again['gameId'] == 'other-selector'
        with pytest.raises(HTTPException) as exc:
            await s._artifact_state({**save,'turns':2}, 'game', snapshot_id=scene['snapshotId'])
        assert exc.value.status_code == 409
    run(work())
    for path in tmp_path.glob('*.json.gz'):
        raw = gzip.decompress(path.read_bytes())
        assert b'playerId' not in raw and b'first-name' not in raw and b'new-name' not in raw
    assert save['gameParameters'] == {}


def test_completed_current_is_offline_and_authorization_runs_before_cache(tmp_path, monkeypatch):
    archive = tmp_path / '1_Rome.tar.gz'; archive.touch()
    monkeypatch.setattr(s, '_backup_folder', lambda name: tmp_path)
    monkeypatch.setattr(s, '_session_statuses', lambda: {'game':'finished'})
    monkeypatch.setattr(s, '_spectate_allowed', lambda *args: True)
    monkeypatch.setattr(s, '_decode_archive', lambda path: {'turns':1})
    fetch = AsyncMock(side_effect=AssertionError('network forbidden'))
    monkeypatch.setattr(s, 'get_save_dict', fetch)
    monkeypatch.setattr(s, 'artifacts', ra.ArtifactCache())
    request = Request({'type':'http','headers':[]})
    async def work():
        response = await s.game_state('game', request, turn='current', snap=None, rfile=None,
                                      part='scene', response=Response())
        assert json.loads(response.body)['turn'] == 1
        assert response.headers['cache-control'] == 'private, no-store'
        monkeypatch.setattr(s, '_spectate_allowed', lambda *args: False)
        with pytest.raises(HTTPException) as exc:
            await s.game_state('game', request, turn='current', snap=None, rfile=None, part='scene')
        assert exc.value.status_code == 403
    run(work())
    fetch.assert_not_awaited()


def test_manifest_retains_same_turn_different_branches(tmp_path):
    import io
    import tarfile
    main, rotation = tmp_path / 'main', tmp_path / 'rotation'
    main.mkdir(); rotation.mkdir()
    def archive(root, value):
        path = root / '1_Rome_same.tar.gz'
        data = encode_save({'turns':1, 'gameId':value}).encode()
        with tarfile.open(path, 'w:gz') as tar:
            info = tarfile.TarInfo('876bb5a6-4544-424b-b70c-d13ace74857e')
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        return path
    original = archive(main, 'original-map')
    archive(rotation, 'new-map')
    items = s._merged_snapshots(main, rotation)
    assert len(items) == 2 and len({x['archiveDigest'] for x in items}) == 2
    old_id = s._archive_identity(original)
    archive(main, 'replacement-map')
    assert s._archive_identity(original) != old_id


def test_reduced_quota_enforced_on_read_after_restart(tmp_path):
    cache = ra.ArtifactCache(str(tmp_path), 0, 4096)
    async def work():
        for i in range(10):
            await cache.get(str(i), lambda: {'value': i})
        leftover = tmp_path / '.artifact-crashed'
        leftover.write_bytes(b'old')
        restarted = ra.ArtifactCache(str(tmp_path), 0, 100)
        await restarted.get('9', lambda: {'value':9})
        assert sum(p.stat().st_size for p in tmp_path.glob('*.json.gz')) <= 100
        assert not leftover.exists()
    run(work())


def test_http_scene_contract(monkeypatch, tmp_path):
    import httpx
    from app.main import app
    monkeypatch.setattr(s, '_spectate_allowed', lambda *args: True)
    monkeypatch.setattr(s, '_backup_folder', lambda _: tmp_path)
    monkeypatch.setattr(s, '_archives', lambda _: [tmp_path / '1_Rome.tar.gz'])
    monkeypatch.setattr(s, '_extract_backup_save_by_idx', lambda *args: {'turns':1})
    monkeypatch.setattr(s, 'artifacts', ra.ArtifactCache())
    monkeypatch.setattr(s.settings, 'api_key', '')
    async def work():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            result = await client.get('/spectator/games/game/state?turn=1&snap=0&part=scene')
            assert result.status_code == 200
            assert result.json()['nativeStatus'] == 'pending'
            assert int(result.headers['content-length']) == len(result.content)
            assert result.headers['cache-control'] == 'private, no-store'
            stale = await client.get('/spectator/games/game/state?turn=1&snap=0&part=full&snapshotId=wrong')
            assert stale.status_code == 409
    run(work())


def test_scene_invalidation_on_rules_revision(monkeypatch):
    monkeypatch.setattr(s, 'artifacts', ra.ArtifactCache(memory_bytes=4096))
    monkeypatch.setattr(s, '_player_id_to_name', lambda: {})
    revision = ['rules-1']
    monkeypatch.setattr(s, 'engine_revision', lambda: revision[0])
    save = {'turns':1}
    async def work():
        a = await s._artifact_state(save, 'game', part='scene')
        revision[0] = 'rules-2'
        b = await s._artifact_state(save, 'game', part='scene')
        assert a['snapshotId'] == b['snapshotId']
        assert a['artifactRevision'] != b['artifactRevision']
        assert s.artifacts.misses == 2
    run(work())


def test_corrupt_read_permission_cleanup_is_optional(tmp_path, monkeypatch):
    cache = ra.ArtifactCache(str(tmp_path), 0, 4096)
    cache.pruned = True
    (tmp_path/'key.json.gz').write_bytes(b'corrupt')
    def denied(*args, **kwargs):
        raise PermissionError('read-only filesystem')
    monkeypatch.setattr(Path, 'unlink', denied)
    assert cache._read('key') is None


def test_failed_write_and_failed_temporary_cleanup_are_optional(tmp_path, monkeypatch):
    cache = ra.ArtifactCache(str(tmp_path), 4096, 4096)
    def denied(*args, **kwargs):
        raise PermissionError('read-only filesystem')
    monkeypatch.setattr(ra.os, 'replace', denied)
    monkeypatch.setattr(Path, 'unlink', denied)
    cache._write('key', {'ok':True})
    assert cache._read('key') == {'ok':True}


def test_acl_summary_is_fresh_and_fails_closed(monkeypatch):
    from app.routers import internal as internal
    monkeypatch.setattr(internal, '_session_statuses', lambda: {'game':'active'})
    fresh = AsyncMock(side_effect=[{'players':[{'playerId':'restored'}]}, None])
    monkeypatch.setattr(internal, '_summarize_game', fresh)
    monkeypatch.setattr(internal, '_summarize_external', AsyncMock(side_effect=AssertionError('stale cache used')))
    internal._external_cache['game'] = (time.monotonic(), {'players':[]})
    async def work():
        assert (await internal.game_summary('game', host='https://external'))['players'][0]['playerId']=='restored'
        with pytest.raises(HTTPException) as exc:
            await internal.game_summary('game', host='https://external')
        assert exc.value.status_code == 503
        monkeypatch.setattr(internal, '_session_statuses', lambda: {})
        with pytest.raises(HTTPException) as exc:
            await internal.game_summary('unknown', host=None)
        assert exc.value.status_code == 404
    try:
        run(work())
    finally:
        internal._external_cache.pop('game', None)
    assert fresh.await_count == 2


def test_jar_settle_cache_and_preserved_mtime_replacement(tmp_path, monkeypatch):
    import os
    jar = tmp_path / 'runtime.jar'
    jar.write_bytes(b'old')
    before = jar.stat()
    calls=[]
    original=ra._hash_file
    monkeypatch.setattr(ra, '_hash_file', lambda p: calls.append(p) or original(p))
    # Simulate the passage of time without sleeping. Settled repeated reads reuse
    # the digest; a replacement changes ctime even when mtime/size are restored.
    clock = time.time_ns() + 3_000_000_000
    monkeypatch.setattr(ra.time, 'time_ns', lambda: clock)
    first = ra.file_digest(jar)
    assert ra.file_digest(jar) == first and len(calls)==1
    replacement = tmp_path/'replacement'
    replacement.write_bytes(b'new')
    os.utime(replacement, ns=(before.st_atime_ns,before.st_mtime_ns))
    os.replace(replacement,jar)
    assert ra.file_digest(jar) != first and len(calls)==2


def test_summary_live_rollback_restored_participant(monkeypatch, tmp_path):
    from app.routers import internal as internal
    monkeypatch.setattr(internal, '_backup_folder', lambda _: tmp_path)
    monkeypatch.setattr(internal, '_current_source', lambda _: ('new-game-uuid', 'https://external'))
    monkeypatch.setattr(internal, '_resolve_uuid', lambda _: pytest.fail('must use current params, not old archive UUID'))
    save = {'turns':2,'civilizations':[{'civName':'Rome','playerId':'restored',
                                      'playerType':'Human','cities':[{}]}]}
    fetch = AsyncMock(side_effect=[{'turns':3,'civilizations':[]}, save])
    monkeypatch.setattr(internal, 'get_save_dict', fetch)
    async def work():
        first = await internal._summarize_game('game','active', fresh_source=True)
        second = await internal._summarize_game('game','active', fresh_source=True)
        assert first['players']==[]
        assert second['turn']==2 and second['players'][0]['playerId']=='restored'
        assert second['players'][0]['alive'] is True
    run(work())
    assert fetch.await_count==2
    fetch.assert_awaited_with('new-game-uuid','https://external')


def test_manifest_no_decode_exact_copy_dedup_and_repacked_retention(tmp_path, monkeypatch):
    import io
    import tarfile
    import shutil
    main, rotation = tmp_path/'main', tmp_path/'rotation'
    main.mkdir(); rotation.mkdir()
    data = encode_save({'turns':1,'gameId':'same'}).encode()
    def pack(path, mtime):
        with tarfile.open(path, 'w:gz') as tar:
            info = tarfile.TarInfo('876bb5a6-4544-424b-b70c-d13ace74857e')
            info.size=len(data); info.mtime=mtime
            tar.addfile(info,io.BytesIO(data))
    a=main/'1_Rome_first.tar.gz'; pack(a,1)
    identical=rotation/'1_Rome_copy.tar.gz'; shutil.copyfile(a,identical)
    repacked=main/'1_Rome_repacked.tar.gz'; pack(repacked,2)
    def forbidden(*args, **kwargs):
        pytest.fail('metadata must not decode/canonicalize historical saves')
    monkeypatch.setattr(s,'_decode_archive',forbidden)
    monkeypatch.setattr(s,'decode_save',forbidden)
    monkeypatch.setattr(s,'save_identity',forbidden)
    items=s._merged_snapshots(main,rotation)
    assert len(items)==2  # exact main copy removed; repacked content conservatively kept
    assert len({x['archiveDigest'] for x in items})==2
    assert any(x.get('rfile')==identical.name for x in items)
    assert all('snapshotId' not in x for x in items)
    assert all(x['archiveDigest'].startswith('sha256:') for x in items)


def test_manifest_revision_invalidates_replacement_with_preserved_mtime(tmp_path, monkeypatch):
    import os
    archive=tmp_path/'1_Rome_saved.tar.gz'
    # Metadata digests opaque compressed bytes; it does not parse a tar at all
    # when game_params supplies the current pointer.
    archive.write_bytes(b'old')
    st=archive.stat()
    monkeypatch.setattr(s,'_spectate_allowed',lambda *args:True)
    monkeypatch.setattr(s,'_backup_folder',lambda _:tmp_path)
    monkeypatch.setattr(s,'_current_source',lambda _:('game-id',None))
    monkeypatch.setattr(s,'_rotate_folder',lambda _:None)
    monkeypatch.setattr(s,'_has_live_save',lambda _:False)
    monkeypatch.setattr(s,'_decode_archive',lambda *_:pytest.fail('metadata inflated archive'))
    request=Request({'type':'http','headers':[]})
    before=s._game_detail('game',request,False)
    archive.write_bytes(b'new')
    os.utime(archive,ns=(st.st_atime_ns,st.st_mtime_ns))
    after=s._game_detail('game',request,False)
    assert before['manifestRevision'] != after['manifestRevision']
    assert before['snapshots'][0]['idx'] == after['snapshots'][0]['idx']
    assert before['snapshots'][0]['archiveDigest'] != after['snapshots'][0]['archiveDigest']


def test_warm_cache_owns_nested_state_without_deepcopy(monkeypatch):
    import copy
    cache = ra.ArtifactCache(memory_bytes=4096)
    original = {'nativeStatus': 'ready', 'tiles': [{'yield': {'food': 2}}],
                'civStats': {'Rome': {'gold': 3}}}

    async def work():
        await cache.get('owned', lambda: original)
        monkeypatch.setattr(copy, 'deepcopy', lambda _: pytest.fail('warm read must not copy'))
        values = await asyncio.gather(*(cache.get('owned', lambda: pytest.fail('warm build'))
                                       for _ in range(10)))
        values[0]['tiles'][0]['yield']['food'] = 999
        values[0]['civStats']['Rome']['playerId'] = 'private'
        for value in values[1:]:
            assert value['tiles'][0]['yield']['food'] == 2
            assert 'playerId' not in value['civStats']['Rome']
        fresh = await cache.get('owned', lambda: pytest.fail('warm build'))
        assert fresh == original
        assert cache.misses == 1
        assert cache.hits == 11

    run(work())


@pytest.mark.parametrize('cancel', [False, True])
def test_warm_read_timeout_or_cancellation_keeps_lane_capacity(monkeypatch, cancel):
    lane = ra.Lane(workers=1, capacity=1)
    cache = ra.ArtifactCache()
    started, release = threading.Event(), threading.Event()
    def blocking_read(key):
        started.set()
        release.wait(2)
        return {'nativeStatus': 'ready'}
    monkeypatch.setattr(ra, 'io_lane', lane)
    monkeypatch.setattr(cache, '_read', blocking_read)
    monkeypatch.setattr(ra.settings, 'replay_wait_seconds', .05)

    async def work():
        task = asyncio.create_task(cache.get('slow', lambda: pytest.fail('must not build')))
        while not started.is_set():
            await asyncio.sleep(.001)
        if cancel:
            task.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else asyncio.TimeoutError):
            await task
        assert lane.pending == 1
        with pytest.raises(ra.Busy):
            await lane.run(lambda: None)
        assert not cache.flights
        release.set()
        for _ in range(100):
            if lane.pending == 0:
                break
            await asyncio.sleep(.001)
        assert lane.pending == 0

    try:
        run(work())
    finally:
        release.set()
        lane.executor.shutdown()
