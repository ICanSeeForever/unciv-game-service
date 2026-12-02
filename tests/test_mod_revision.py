import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from app.launchers.local import LocalGameLauncher

class ModRevisionTests(unittest.TestCase):
    def install(self, ref, failure_at=None):
        calls = []
        async def run(*args, **kwargs):
            calls.append(args)
            proc = AsyncMock()
            proc.returncode = 1 if len(calls) == failure_at else 0
            proc.communicate.return_value = (b'git output', None)
            return proc
        with tempfile.TemporaryDirectory() as tmp, \
             patch('app.launchers.local.settings.unciv_jar_path', str(Path(tmp)/'Unciv.jar')), \
             patch('app.launchers.local.asyncio.create_subprocess_exec', side_effect=run), \
             patch.object(LocalGameLauncher, '_extract_builtin_jsons'), \
             patch.object(LocalGameLauncher, '_publish_mod', new_callable=AsyncMock):
            asyncio.run(LocalGameLauncher().clone_mod('https://github.com/ravignir/RekMOD/tree/' + ref))
        return calls
    def test_pinned_revision_fetches_exact_commit(self):
        sha = 'dd3cae48eb1d0079bfd38d3c8df7a632e7ae62ad'
        calls = self.install(sha)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[1][-2:], ('https://github.com/ravignir/RekMOD.git', sha))
        self.assertEqual(calls[2][-3:], ('checkout', '--detach', 'FETCH_HEAD'))
        self.assertTrue(calls[0][-1].endswith('/mods/RekMOD'))
    def test_branch_clone_unchanged(self):
        calls = self.install('main')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][:6], ('git', 'clone', '--branch', 'main', '--depth', '1'))
    def test_failed_fetch_stops_install(self):
        with self.assertRaisesRegex(RuntimeError, 'installation failed'):
            self.install('a'*40, failure_at=2)

    def test_builtin_extraction_preserves_mod(self):
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jar = root/'Unciv.jar'
            with zipfile.ZipFile(jar, 'w') as z:
                z.writestr('jsons/Civ V - Gods & Kings/Speeds.json', '[]')
            mod = root/'mods'/'RekMOD'/'jsons'
            mod.mkdir(parents=True)
            (mod/'Nations.json').write_text('[]')
            with patch('app.launchers.local.settings.unciv_jar_path', str(jar)):
                LocalGameLauncher()._extract_builtin_jsons()
            self.assertTrue((root/'jsons/Civ V - Gods & Kings/Speeds.json').exists())
            self.assertTrue((mod/'Nations.json').exists())

class SSHModRevisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_pinned_and_branch_remote_install_extracts_selected_jar(self):
        from app.launchers.ssh import SSHGameLauncher
        from unittest.mock import MagicMock
        for revision in ('a' * 40, 'release/classic'):
            with self.subTest(revision=revision):
                conn = AsyncMock()
                connection = MagicMock()
                connection.__aenter__ = AsyncMock(return_value=conn)
                connection.__aexit__ = AsyncMock(return_value=False)
                with patch('app.launchers.ssh.asyncssh.connect', return_value=connection), \
                     patch('app.launchers.ssh.settings.ssh_sudo_password', ''), \
                     patch('app.launchers.ssh.settings.ssh_unciv_work_dir', '/srv/unciv classic'), \
                     patch('app.launchers.ssh.settings.ssh_unciv_jar_path', '/srv/unciv classic/Unciv.jar'):
                    await SSHGameLauncher().clone_mod('https://github.com/ravignir/RekMOD/tree/' + revision)
                command = conn.run.call_args_list[-1].args[0]
                if revision == 'a' * 40:
                    self.assertIn('git fetch --depth 1 https://github.com/ravignir/RekMOD.git ' + revision, command)
                    self.assertIn('git checkout --detach FETCH_HEAD', command)
                    self.assertNotIn('git clone --branch', command)
                else:
                    self.assertIn('git clone --branch release/classic --depth 1', command)
                self.assertIn("cd '/srv/unciv classic/mods/RekMOD'", command)
                self.assertIn("unzip -o '/srv/unciv classic/Unciv.jar' 'jsons/*'", command)
                self.assertTrue(conn.run.call_args.kwargs['check'])
