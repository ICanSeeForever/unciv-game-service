import asyncio
import importlib
import json
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.config import settings
from app.game import engines as e, native_stats as n
from app.game.parser import encode_save
from app.launchers.custom import CustomGameLauncher
from app.launchers.local import LocalGameLauncher
from app.services.replay_artifacts import engine_revision


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'civ_path', str(tmp_path))
    monkeypatch.setattr(settings, 'launcher_type', 'local')
    return tmp_path


def test_contract_and_allowlist(isolated):
    from app.routers.games import StartGameRequest, start_game
    assert StartGameRequest(config={}).engine_variant == 'official'
    for variant, url in [('evil', None), (e.CUSTOM, e.CUSTOM_URL + '?x'),
                         ('official', e.CUSTOM_URL)]:
        with pytest.raises(HTTPException) as exc:
            asyncio.run(start_game(StartGameRequest(config={}, engine_variant=variant, jar_url=url)))
        assert exc.value.status_code == 422
    e.validate_variant(e.CUSTOM, e.CUSTOM_URL)
    with patch.object(settings, 'launcher_type', 'ssh'), pytest.raises(ValueError):
        e.validate_variant(e.CUSTOM, e.CUSTOM_URL)


def test_persistent_provenance_and_historical_versions(isolated):
    uid = str(uuid4())
    e.record_engine(uid, e.CUSTOM)
    importlib.reload(e)  # fresh process-like module state; disk provenance survives
    assert e.variant_for_save({'gameId': uid}) == e.CUSTOM
    assert e.variant_for_save({'gameId': uid, 'version': {'number': 4, 'createdWith': {'text': '4.22.17'}}}) == e.OFFICIAL
    assert e.variant_for_save({'gameId': uid, 'version': {'number': 5}}) == e.CUSTOM
    assert e.variant_for_save({'version': {'number': 5, 'createdWith': {'text': '5.0.4-custom'}}}) == e.CUSTOM
    for version in ('5.0.5-custom', {'number': 5}):
        with pytest.raises(ValueError):
            e.variant_for_save({'version': version})
    path = isolated / 'engine-provenance' / f'{uid}.json'
    path.write_text('{broken')
    with pytest.raises(ValueError):
        e.variant_for_save({'gameId': uid})


def test_alternating_runtimes_fail_closed(isolated):
    custom = e.runtime(e.CUSTOM)
    assert custom._prep_lock is not n._prep_lock
    assert custom._compute_lock is not n._compute_lock
    assert custom._cache is not n._cache
    assert custom._ENGINE_DIR == e.engine_root() / 'stats'
    assert custom._LIVE_MODS_DIR == e.engine_root() / 'mods'
    save = encode_save({'version': '5.0.4-custom'})
    with patch.object(custom, '_compute_income_native', return_value={'custom': {}}) as c, \
         patch.object(n, '_compute_income_native', return_value={'official': {}}) as o:
        assert n.compute_income_native(save) == {'custom': {}}
        assert n.compute_income_native(encode_save({})) == {'official': {}}
        assert n.compute_income_native(save) == {'custom': {}}
        assert c.call_count == 2 and o.call_count == 1
        c.return_value = None
        assert n.compute_income_native(save) is None
        assert n.compute_income_native(encode_save({'version': '9-custom'})) is None
        assert o.call_count == 1


def test_custom_fingerprints_and_invalidation(isolated):
    custom = e.runtime(e.CUSTOM)
    jar = Path(custom._JAR)
    jar.parent.mkdir(parents=True)
    jar.write_bytes(b'one')
    rev = engine_revision(e.CUSTOM)
    assert rev != engine_revision()
    custom._invalidate_if_jar_changed()
    custom._ready = True
    custom._cache['old'] = b'cache'
    jar.write_bytes(b'two')
    with patch.object(custom, '_kill_daemon') as kill:
        custom._invalidate_if_jar_changed()
    kill.assert_called_once()
    assert custom._ready is None and not custom._cache
    assert engine_revision(e.CUSTOM) != rev


def test_custom_launch_never_uses_official_jar(isolated):
    custom = CustomGameLauncher()
    official = LocalGameLauncher()
    assert custom.jar_path != official.jar_path
    with patch.object(LocalGameLauncher, 'launch') as launch:
        with pytest.raises(RuntimeError, match='unavailable'):
            asyncio.run(custom.launch({}))
        Path(custom.jar_path).parent.mkdir(parents=True)
        Path(custom.jar_path).write_bytes(b'corrupt')
        with pytest.raises(RuntimeError, match='checksum'):
            asyncio.run(custom.launch({}))
        launch.assert_not_called()
    with pytest.raises(ValueError, match='allowlisted'):
        asyncio.run(custom.update('https://example.com/UncivCustom.jar'))


def test_download_checks_digest_before_publish(isolated):
    class Response:
        content = b'not-the-pinned-release'
        def raise_for_status(self): pass
    class Client:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, url): return Response()
    with patch('app.launchers.custom.httpx.AsyncClient', return_value=Client()):
        with pytest.raises(ValueError, match='checksum'):
            asyncio.run(CustomGameLauncher().update())
    assert not Path(CustomGameLauncher().jar_path).exists()


def test_creation_records_engine_before_reading_generated_save(isolated, monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from app.routers import games
    from app.services.task_manager import Task, TaskStatus
    uid = str(uuid4())
    launcher = Mock()
    launcher.update = AsyncMock()
    launcher.prepare_builtin_ruleset = AsyncMock()
    launcher.launch = AsyncMock(return_value=f'Game started successfully with game id: {uid}')
    monkeypatch.setattr(games, 'get_launcher', lambda variant: launcher)
    monkeypatch.setattr(games, 'get_start_lock', asyncio.Lock)
    async def read(game_id):
        assert game_id == uid
        assert e.variant_for_save({'gameId': uid}) == e.CUSTOM
        return {}
    monkeypatch.setattr(games, 'get_save_dict', read)
    task = Task(id='custom-start')
    asyncio.run(games._run_start_game(task, games.StartGameRequest(
        config={}, engine_variant=e.CUSTOM, builtin_ruleset='Civ V - Gods & Kings', nochecks=True)))
    assert task.status == TaskStatus.done
    launcher.update.assert_awaited_once_with(e.CUSTOM_URL)
    assert task.result['game_id'] == uid


def test_spectate_uuid_rewrite_copies_custom_provenance(isolated, monkeypatch):
    import io
    import tarfile
    from app.game import fetcher
    old, new = str(uuid4()), str(uuid4())
    e.record_engine(old, e.CUSTOM)
    payload = encode_save({'gameId': old, 'civilizations': []}).encode()
    archive = isolated / 'save.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        entry = tarfile.TarInfo(old)
        entry.size = len(payload)
        tar.addfile(entry, io.BytesIO(payload))
    monkeypatch.setattr(fetcher, 'write_save', lambda *_: None)
    monkeypatch.setattr(fetcher, 'write_preview', lambda *_: None)
    monkeypatch.setattr(fetcher, 'build_preview_from_save', lambda _: {})
    fetcher.load_spectate_backup(archive, new)
    assert e.variant_for_save({'gameId': new}) == e.CUSTOM


def test_unknown_custom_artifact_is_service_unavailable(isolated):
    from app.routers.spectator import _artifact_state
    with pytest.raises(HTTPException) as exc:
        asyncio.run(_artifact_state({'version': 'future-custom'}, 'imported'))
    assert exc.value.status_code == 503
