import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from app.services import creation_transport as transport
from app.services import creation_publish as publish
from app.launchers.local import LocalGameLauncher
from app.launchers.custom import CustomGameLauncher


def test_local_uses_selected_jar(monkeypatch, tmp_path):
    class Selected(LocalGameLauncher):
        @property
        def jar_path(self): return str(tmp_path / "selected.jar")
    async def scenario():
        async with transport.staging_engine(Selected()) as jar:
            assert jar == str(tmp_path / "selected.jar")
    asyncio.run(scenario())


def test_custom_noupdate_does_not_bypass_checksum(monkeypatch, tmp_path):
    jar = tmp_path / "damaged.jar"
    jar.write_bytes(b"not-the-custom-engine")
    class Damaged(CustomGameLauncher):
        @property
        def jar_path(self): return str(jar)
    async def scenario():
        async with transport.staging_engine(Damaged()):
            pytest.fail("unverified custom jar must not reach staging")
    with pytest.raises(publish.CreationPublishError):
        asyncio.run(scenario())


def test_publication_receives_exact_snapshot(monkeypatch):
    sender = AsyncMock(return_value="final-id")
    monkeypatch.setattr(transport, "publish_final_game", sender)
    final = SimpleNamespace(game_id="final-id")
    config = {"serverPassword": "private"}
    assert asyncio.run(transport.publish_staged(
        LocalGameLauncher(), "/isolated/engine.jar", config, final)) == "final-id"
    sender.assert_awaited_once_with("/isolated/engine.jar", config, final)


def test_publisher_does_not_accept_missing_ack(monkeypatch, tmp_path):
    jar = tmp_path / "engine.jar"
    jar.write_bytes(b"fake")
    run = AsyncMock(return_value="something else")
    monkeypatch.setattr(publish, "run_private_process", run)
    final = SimpleNamespace(game_id="final-id", save_text="FINAL")
    with pytest.raises(publish.CreationPublishError, match="acknowledgment"):
        asyncio.run(publish.publish_final_game(str(jar), {}, final))
    assert run.await_count == 2
    assert "CreationPublisher" in run.call_args.args


def test_subprocess_failure_never_exposes_native_stderr():
    with pytest.raises(publish.CreationPublishError) as exc:
        asyncio.run(publish.run_private_process(
            "python", "-c", "raise RuntimeError('Mount Fuji at 12,13')", cwd="/tmp"))
    assert "Mount Fuji" not in str(exc.value)


def test_ssh_snapshot_and_publication_keep_remote_namespace(monkeypatch, tmp_path):
    import asyncssh
    from app.launchers.ssh import SSHGameLauncher
    from pathlib import Path
    calls = []
    class Stream:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def write(self, value): calls.append(('write', value))
    class Sftp:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, source, target, **kwargs):
            calls.append(('get', source))
            if kwargs.get('recurse'): Path(target).mkdir()
            else: Path(target).write_bytes(b'exact-remote-jar')
        async def exists(self, path): return True
        async def put(self, source, target, **kwargs): calls.append(('put', source, target))
        async def chmod(self, *args): pass
        def open(self, *args): return Stream()
    class Connection:
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        def start_sftp_client(self): return Sftp()
        async def run(self, command, **kwargs):
            calls.append(('run', command))
            return SimpleNamespace(exit_status=0, stdout='PUBLISHED_GAME_ID=final-id\n')
    monkeypatch.setattr(asyncssh, 'connect', lambda **kwargs: Connection())
    monkeypatch.setattr(transport, 'run_private_process', AsyncMock(return_value=''))
    launcher = SSHGameLauncher()
    monkeypatch.setattr(launcher, '_sudo', lambda command: command)
    monkeypatch.setattr(launcher, '_connect_kwargs', lambda: {'host': 'original-remote'})
    monkeypatch.setattr(transport, 'settings', SimpleNamespace(
        ssh_unciv_jar_path='/remote/selected.jar', ssh_unciv_work_dir='/remote/runtime'))
    async def scenario():
        async with transport.staging_engine(launcher) as jar:
            assert Path(jar).read_bytes() == b'exact-remote-jar'
            assert ('get', '/remote/selected.jar') in calls
            assert ('get', '/remote/runtime/mods') in calls
            (Path(jar).parent / 'jsons').mkdir()
            result = await transport.publish_staged(launcher, jar,
                {'serverPassword': 'fixture'}, SimpleNamespace(game_id='final-id', save_text='FINAL'))
            assert result == 'final-id'
            remote = [command for kind, *rest in calls if kind == 'run' for command in rest
                      if 'CreationPublisher' in command]
            assert len(remote) == 1
            assert 'cd /tmp/unciv-final-publish-' in remote[0]
            assert 'engine.jar' in remote[0] and '/remote/selected.jar' not in remote[0]
            assert any(row[0] == 'put' and row[1] == jar for row in calls)
            saved = jar
        assert not Path(saved).exists()
    asyncio.run(scenario())
