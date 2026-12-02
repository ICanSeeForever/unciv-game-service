"""Classic startup/replay regressions: no iron rules leaking into classic saves."""
import asyncio
import io
import tarfile
from unittest.mock import AsyncMock, Mock

import pytest

from app.game import native_stats as n
from app.routers import games, spectator
from app.services.task_manager import Task


def rules(root, name, value='[]'):
    d = root / name / 'jsons'
    d.mkdir(parents=True, exist_ok=True)
    (d / 'Nations.json').write_text(value)
    return d


def test_live_classic_without_speeds_and_switch_retains_snapshot(tmp_path, monkeypatch):
    source, live, engine = tmp_path/'source', tmp_path/'live', tmp_path/'engine'
    rules(source/'mods', 'RekMOD', 'bundled')
    rules(source/'mods', 'RekMOD iron', 'bundled iron')
    classic = rules(live, 'RekMOD', 'current classic')
    monkeypatch.setattr(n, '_SRC_DIR', source)
    monkeypatch.setattr(n, '_LIVE_MODS_DIR', live)
    monkeypatch.setattr(n, '_ENGINE_DIR', engine)
    monkeypatch.setattr(n, '_clone_engine_mod', lambda _: False)
    n._install_engine_mod()
    installed = engine/'mods'/'RekMOD'/'jsons'
    assert (installed/'Nations.json').read_text() == 'current classic'
    # Deleted upstream tables must not linger in the installed ruleset.
    (installed/'obsolete.json').write_text('[]')
    n._install_engine_mod()
    assert not (installed/'obsolete.json').exists()
    import shutil
    shutil.rmtree(live/'RekMOD')
    rules(live, 'RekMOD iron', 'current iron')
    n._install_engine_mod()
    assert (installed/'Nations.json').read_text() == 'current classic'
    assert (engine/'mods'/'RekMOD iron'/'jsons'/'Nations.json').read_text() == 'current iron'


def test_any_classic_rules_change_invalidates_daemon_and_cache(tmp_path, monkeypatch):
    d = rules(tmp_path/'live', 'RekMOD')
    monkeypatch.setattr(n, '_LIVE_MODS_DIR', tmp_path/'live')
    monkeypatch.setattr(n, '_ENGINE_DIR', tmp_path/'engine')
    monkeypatch.setattr(n, '_mod_sig', n._live_mod_sig())
    monkeypatch.setattr(n, '_ready', True)
    monkeypatch.setattr(n, '_cache', {'old': {}})
    kill = Mock()
    monkeypatch.setattr(n, '_kill_daemon', kill)
    n._invalidate_if_mod_changed()
    kill.assert_not_called()
    (d/'Policies.json').write_text('[{"name":"new policy"}]')
    n._invalidate_if_mod_changed()
    kill.assert_called_once()
    assert n._ready is None
    assert n._cache == {}
    # Disappearing clone is not a downgrade or reason to restart again.
    import shutil
    shutil.rmtree(d.parent)
    n._invalidate_if_mod_changed()
    kill.assert_called_once()


@pytest.mark.parametrize('base', ['RekMOD', 'Civ V - Gods & Kings'])
def test_non_iron_speed_not_remapped(base, monkeypatch):
    monkeypatch.setattr(spectator, '_engine_iron_speeds', lambda: ({'Solo-iron'}, 'Solo-iron'))
    save = {'gameParameters': {'baseRuleset': base, 'speed': 'Standard'}}
    spectator._remap_speed_for_engine(save)
    assert save['gameParameters']['speed'] == 'Standard'


def test_iron_speed_lookup_follows_live_changes(tmp_path, monkeypatch):
    d = rules(tmp_path, 'RekMOD iron')
    monkeypatch.setattr(n, '_LIVE_MODS_DIR', tmp_path)
    for version in ('4.6.5', '4.7.0'):
        speed = 'Multiplayer-iron-' + version
        (d/'Speeds.json').write_text('[{"name":"' + speed + '"}]')
        save = {'gameParameters': {'baseRuleset': 'RekMOD iron', 'speed': 'Multiplayer-iron-4.5.2fix'}}
        spectator._remap_speed_for_engine(save)
        assert save['gameParameters']['speed'] == speed


@pytest.mark.parametrize('builtin,noupdate', [(False, False), (True, False), (False, True)])
def test_start_updates_jar_before_rules_and_clones_each_start(builtin, noupdate, monkeypatch):
    launcher = Mock()
    for method in ('update', 'clone_mod', 'prepare_builtin_ruleset', 'launch'):
        setattr(launcher, method, AsyncMock(return_value='no id'))
    monkeypatch.setattr(games, 'get_launcher', lambda: launcher)
    monkeypatch.setattr(games, 'get_start_lock', asyncio.Lock)
    body = games.StartGameRequest(config={}, jar_url='jar-url', noupdate=noupdate,
        builtin_ruleset='Civ V - Gods & Kings' if builtin else None,
        mod_git_url=None if builtin else 'https://github.com/ravignir/RekMOD/tree/master')
    for index in range(2):
        asyncio.run(games._run_start_game(Task(id=str(index)), body))
    calls = [call[0] for call in launcher.mock_calls]
    prep = 'prepare_builtin_ruleset' if builtin else 'clone_mod'
    expected = ([] if noupdate else ['update']) + [prep, 'launch']
    assert calls == expected * 2


def test_spectate_backup_preserves_classic_rules(tmp_path, monkeypatch):
    from app.game import fetcher, parser
    save = {'gameId': 'old-id', 'gameParameters': {'baseRuleset': 'RekMOD', 'speed': 'Quick'},
            'civilizations': [{'civName': 'Spectator', 'playerId': 'viewer'}]}
    payload = parser.encode_save(save).encode()
    archive = tmp_path/'backup.tar.gz'
    with tarfile.open(archive, 'w:gz') as tar:
        entry = tarfile.TarInfo('old-id')
        entry.size = len(payload)
        tar.addfile(entry, io.BytesIO(payload))
    monkeypatch.setattr(fetcher.settings, 'civ_path', str(tmp_path))
    captured = []
    monkeypatch.setattr(fetcher, 'write_save', lambda _, data: captured.append(data))
    monkeypatch.setattr(fetcher, 'write_preview', lambda *_: None)
    monkeypatch.setattr(fetcher, 'build_preview_from_save', lambda _: {})
    assert fetcher.load_spectate_backup(archive, 'new-id') == 'viewer'
    import base64, gzip, json
    result = json.loads(gzip.decompress(base64.b64decode(captured[0])))
    assert result['gameParameters'] == {'baseRuleset': 'RekMOD', 'speed': 'Quick', 'anyoneCanSpectate': True}


def test_jar_update_retains_classic_replay_snapshot(tmp_path, monkeypatch):
    rules(tmp_path/'mods', 'RekMOD', 'last live classic')
    rules(tmp_path/'jsons', 'builtin')
    (tmp_path/'StatDaemon.class').write_text('old compiled wrapper')
    monkeypatch.setattr(n, '_ENGINE_DIR', tmp_path)
    monkeypatch.setattr(n, '_jar_sig', (1, 10))
    monkeypatch.setattr(n, '_ready', True)
    monkeypatch.setattr(n, '_cache', {})
    monkeypatch.setattr(n, '_current_jar_sig', lambda: (2, 20))
    monkeypatch.setattr(n, '_kill_daemon', Mock())
    n._invalidate_if_jar_changed()
    assert (tmp_path/'mods'/'RekMOD'/'jsons'/'Nations.json').read_text() == 'last live classic'
    assert not (tmp_path/'jsons').exists()
    assert not (tmp_path/'StatDaemon.class').exists()
    assert n._ready is None


def test_incomplete_clone_ignored_then_eagerly_snapshotted(tmp_path, monkeypatch):
    from app.launchers.local import LocalGameLauncher
    mod = rules(tmp_path/'live', 'RekMOD', 'new classic').parent
    (mod/'.git').mkdir()
    monkeypatch.setattr(n, '_LIVE_MODS_DIR', tmp_path/'live')
    monkeypatch.setattr(n, '_ENGINE_DIR', tmp_path/'engine')
    monkeypatch.setattr(n, '_mod_sig', {})
    monkeypatch.setattr(n, '_ready', None)
    assert n._live_mod_dir('RekMOD') is None
    assert n._live_mod_sig() == {}
    asyncio.run(LocalGameLauncher()._publish_mod(mod))
    assert n._live_mod_dir('RekMOD') == mod
    assert (tmp_path/'engine'/'mods'/'RekMOD'/'jsons'/'Nations.json').read_text() == 'new classic'
    assert not (tmp_path/'engine'/'mods'/'RekMOD'/'.git').exists()
