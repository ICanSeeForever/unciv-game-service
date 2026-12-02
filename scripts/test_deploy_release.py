import copy
import unittest
from unittest.mock import patch
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import deploy_release as release
from deploy_release import activate, migrate_override

class ReleaseTests(unittest.TestCase):
    def test_only_emergency_pins_removed(self):
        original = {'services': {'unciv-game-service': {
            'build': {'context': '/var/docker/releases/replay-20261201/game-sha', 'args': {'MODE': 'prod'}},
            'image': 'local/unciv-game-service:replay-sha',
            'environment': {'REPLAY_CACHE_DIR': '/data/replay-cache', 'UNCIV_UPLOAD_PROXY': 'keep'},
            'volumes': ['/cache:/data/replay-cache'], 'ports': ['8085:8080']},
            'other': {'image': 'untouched'}}, 'networks': {'shared': {'external': True}}}
        before = copy.deepcopy(original)
        result = migrate_override(original, 'unciv-game-service')
        expected = copy.deepcopy(original)
        del expected['services']['unciv-game-service']['build']['context']
        del expected['services']['unciv-game-service']['image']
        self.assertEqual(result, expected)
        self.assertEqual(original, before)
        self.assertEqual(migrate_override(result, 'unciv-game-service'), result)

    def test_empty_pin_cleanup_and_unknown_override_rejected(self):
        result = migrate_override({'services': {'unciv-web': {'build': {'context': '/var/docker/releases/replay-20261201/web'}, 'image': 'local/unciv-web:replay-abc'}}}, 'unciv-web')
        self.assertEqual(result, {'services': {'unciv-web': {}}})
        with self.assertRaises(ValueError):
            migrate_override({'services': {'unciv-web': {'image': 'custom:operator'}}}, 'unciv-web')

    def test_failed_health_rolls_back_exact_image_and_verifies(self):
        events = []
        def compose(*args): events.append(args)
        def verify(service, image):
            events.append(('verify', image))
            if image == 'new': raise RuntimeError('unhealthy')
        with self.assertRaisesRegex(RuntimeError, 'unhealthy'):
            activate(compose, 'candidate', 'saved', 'unciv-web', 'new', 'old-id', verify)
        self.assertEqual(events, [('candidate', 'up', '-d', '--no-build', '--no-deps', 'unciv-web'), ('verify', 'new'), ('saved', 'up', '-d', '--no-build', '--no-deps', 'unciv-web'), ('verify', 'old-id')])

    def test_failed_recreate_also_rolls_back(self):
        events = []
        def compose(config, *args):
            events.append(config)
            if config == 'candidate': raise RuntimeError('recreate')
        with self.assertRaisesRegex(RuntimeError, 'recreate'):
            activate(compose, 'candidate', 'rollback', 'unciv-web', 'new', 'old', lambda *args: events.append(args))
        self.assertEqual(events, ['candidate', 'rollback', ('unciv-web', 'old')])

    def test_build_failure_preserves_running_service_and_override(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            service = 'unciv-game-service'
            root = base / 'compose' / service
            root.mkdir(parents=True)
            original = json.dumps({'services': {service: {'image': 'local/unciv-game-service:replay-old', 'environment': {'REPLAY_CACHE_DIR': '/cache'}}}})
            (root / 'docker-compose.override.yml').write_text(original)
            (root / 'docker-compose.yml').write_text('services: {}')
            (root / '.env').write_text('PRIVATE=retained')
            archive = base / 'source.tar'
            sha = 'a' * 40
            with tarfile.open(archive, 'w', format=tarfile.PAX_FORMAT, pax_headers={'comment': sha}) as tar:
                tar.addfile(tarfile.TarInfo('Dockerfile'))
            commands = []
            def runner(*args, **kwargs):
                commands.append(args)
                if args[:2] == ('docker', 'inspect'):
                    return json.dumps([{'Image': 'old-image-id', 'Config': {'Labels': {'com.docker.compose.project': service}}}])
                if args[:3] == ('docker', 'compose', 'config'):
                    return json.dumps({'services': {service: {'build': {'context': '/old'}, 'image': 'old-tag'}}})
                if args[0] == 'timeout':
                    raise subprocess.CalledProcessError(1, args)
                return ''
            with patch.object(release, 'COMPOSE_ROOT', base / 'compose'), patch.object(release, 'RELEASE_ROOT', base / 'releases'), patch.object(release, 'LOCK_PATH', base / 'lock'), patch.object(release, 'run', runner), patch.object(release.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, ['build'])):
                with self.assertRaises(subprocess.CalledProcessError):
                    release.deploy(service, sha, archive)
            self.assertEqual((root / 'docker-compose.override.yml').read_text(), original)
            self.assertFalse(any('up' in command or 'reset' in command or 'down' in command for command in commands))
            backups = list((base / 'releases').glob('*/*/rollback.json'))
            self.assertEqual(len(backups), 1)
            self.assertEqual(json.loads(backups[0].read_text())['services'][service]['image'], 'old-image-id')
            self.assertEqual((backups[0].parent / '.env.before').read_text(), 'PRIVATE=retained')

    def test_success_never_runs_rollback(self):
        events = []
        activate(lambda *args: events.append(args), 'new', 'old', 'unciv-web', 'new-id', 'old-id', lambda *args: None)
        self.assertEqual(len(events), 1)


class TransactionTests(unittest.TestCase):
    def test_lock_timeout(self):
        with patch.object(release.fcntl, 'flock', side_effect=BlockingIOError), patch.object(release.time, 'monotonic', side_effect=[0, 301]):
            with self.assertRaises(TimeoutError): release.acquire_lock(object())

    def scenario(self, failure=None, migration=False):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            service = 'unciv-game-service' if migration else 'unciv-web'
            root = base / 'compose' / service
            root.mkdir(parents=True)
            override = root / 'docker-compose.override.yml'
            original = {'services': {service: {'image': f'local/{service}:replay-old', 'build': {'context': '/var/docker/releases/replay-20261201/web'}, 'environment': {'KEEP': 'yes'}, 'volumes': ['/cache:/cache']}}}
            if migration:
                original['services'][service]['environment']['UNCIV_UPLOAD_PROXY'] = 'http://old-proxy'
            override.write_text(json.dumps(original))
            (root / 'docker-compose.yml').write_text('services: {}')
            state = {'image': 'old-id', 'config': None, 'tag': None}
            events = []
            def runner(*args, **kwargs):
                events.append(args)
                if args[:2] == ('docker', 'inspect'):
                    labels = {'com.docker.compose.project': service}
                    if state['config']: labels['com.docker.compose.project.config_files'] = state['config']
                    return json.dumps([{'Image': state['image'], 'Config': {'Labels': labels}}])
                if args[:3] == ('docker', 'image', 'inspect'):
                    return json.dumps([{'Id': state['tag'], 'Config': {'Labels': {'org.opencontainers.image.revision': args[-1].split('git-')[-1]}}}])
                if 'config' in args and '--format' in args:
                    return Path(args[args.index('-f') + 1]).read_text() if '-f' in args else override.read_text()
                if 'up' in args:
                    config = Path(args[args.index('-f') + 1])
                    state['config'] = str(config)
                    state['image'] = json.loads(config.read_text())['services'][service]['image']
                return ''
            def verifier(service, image):
                if failure and image == f'local/{service}:git-' + 'b' * 40:
                    if failure == 'signal':
                        release.signal.raise_signal(release.signal.SIGTERM)
                    raise RuntimeError('health failed')
                self.assertEqual(state['image'], image)
            with patch.object(release, 'COMPOSE_ROOT', base / 'compose'), patch.object(release, 'RELEASE_ROOT', base / 'releases'), patch.object(release, 'LOCK_PATH', base / 'lock'), patch.object(release, 'run', runner), patch.object(release.subprocess, 'run'), patch.object(release, 'health', verifier), patch.object(release, 'upload_proxy_environment', return_value={'UNCIV_UPLOAD_PROXY': 'http://new-proxy'}):
                for letter in ('a', 'b'):
                    sha = letter * 40
                    archive = base / (letter + '.tar')
                    with tarfile.open(archive, 'w', format=tarfile.PAX_FORMAT, pax_headers={'comment': sha}) as tar:
                        tar.addfile(tarfile.TarInfo('Dockerfile'))
                    state['tag'] = f'local/{service}:git-' + sha
                    if letter == 'b' and failure:
                        with self.assertRaises((RuntimeError, InterruptedError)):
                            release.deploy(service, sha, archive, 'secret.json' if migration and letter == 'b' else None)
                    else:
                        release.deploy(service, sha, archive, 'secret.json' if migration and letter == 'b' else None)
                expected = ('a' if failure else 'b') * 40
                pointer = json.loads((base / 'releases' / service / 'active.json').read_text())
                self.assertEqual(pointer['sha'], expected)
                pins = json.loads(override.read_text())['services'][service]
                self.assertEqual(pins['image'], f'local/{service}:git-' + expected)
                self.assertIn(expected, pins['build']['context'])
                self.assertEqual(pins['environment'], {'KEEP': 'yes', **({'UNCIV_UPLOAD_PROXY': 'http://old-proxy' if failure else 'http://new-proxy'} if migration else {})})
                # Normal root Compose and next deploy see the same runtime/pins,
                # including after rollback config_files points to rollback.json.
                active = json.loads(Path(state['config']).read_text())
                release.validate_active(json.loads(override.read_text()), active, pointer, service, {'Image': state['image']})
                changed = json.loads(override.read_text())
                changed['services'][service]['environment']['KEEP'] = 'drift'
                with self.assertRaises(ValueError):
                    release.validate_active(changed, active, pointer, service, {'Image': state['image']})
                self.assertFalse(any('down' in c or 'reset' in c for c in events))

    def test_two_releases_root_pins_and_drift(self): self.scenario()
    def test_second_release_health_failure_restores_config_pointer_image(self): self.scenario('health')
    def test_sigterm_during_activation_restores_config_pointer_image(self): self.scenario('signal')

    def test_proxy_migration_preserves_pins_and_next_release_invariant(self): self.scenario(migration=True)
    def test_proxy_migration_failure_restores_old_environment(self): self.scenario('health', migration=True)

    def test_proxy_secret_encoding_and_sanitized_errors(self):
        data = {'proxies': [
            {'name': 'Lithium', 'url': 'http://167.172.169.173:8888'},
            {'name': 'Helium', 'url': 'http://31.56.85.170:25288', 'username': 'u@,:$', 'password': 'p/:,#$'}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'secret.json'
            path.write_text(json.dumps(data))
            result = release.upload_proxy_environment(path)['UNCIV_UPLOAD_PROXY']
            self.assertEqual(result, 'http://167.172.169.173:8888,http://u%40%2C%3A%24:p%2F%3A%2C%23%24@31.56.85.170:25288')
            data['proxies'][1]['url'] = 'http://credential-secret@retired:bad-port'
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, '^Invalid host upload proxy secret; inspect protected file$'):
                release.upload_proxy_environment(path)

    def test_real_health_propagates_termination_signal(self):
        def runner(*args):
            release.signal.raise_signal(release.signal.SIGTERM)
            self.fail('termination signal was swallowed')
        with release.termination_guard():
            with self.assertRaises(InterruptedError):
                release.health('unciv-web', 'image', runner=runner, delay=0)

    def test_outer_timeout_exceeds_compose_kill_grace(self):
        with patch.object(release.subprocess, 'check_output', return_value='ok') as call:
            release.run('timeout', '--kill-after=10', '180', 'docker', 'compose')
        self.assertGreater(call.call_args.kwargs['timeout'], 180 + 10)

if __name__ == '__main__': unittest.main()
