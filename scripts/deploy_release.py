#!/usr/bin/env python3
"""Exact-commit Compose release; run as root on the deployment host (stdlib only)."""
import argparse
import copy
import fcntl
import json
import os
from pathlib import Path
import re
import signal
from contextlib import contextmanager
import subprocess
import tarfile
import time
import urllib.request
from urllib.parse import quote, urlsplit

COMPOSE_ROOT = Path('/var/docker/compose')
RELEASE_ROOT = Path('/var/docker/releases/actions')
LOCK_PATH = Path('/var/lock/unciv-actions-release.lock')

SERVICES = {'unciv-core-service': 8087, 'unciv-game-service': 8085, 'unciv-web': 8089}

def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True, stderr=subprocess.PIPE, timeout=210)

def write(path, obj):
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(obj, indent=2) + '\n')
    temporary.replace(path)

def migrate_override(obj, service, source=None, image=None):
    """Replace recognized emergency/Actions pins; preserve operational settings."""
    result = copy.deepcopy(obj)
    node = result.get('services', {}).get(service, {})
    build = node.get('build')
    if isinstance(build, dict) and 'context' in build:
        if not (build['context'].startswith('/var/docker/releases/replay-20261201/') or build['context'].startswith(str(RELEASE_ROOT / service) + '/')):
            raise ValueError('Unrecognized build context override; review required')
        del build['context']
        if not build:
            del node['build']
    elif build is not None and not isinstance(build, dict):
        raise ValueError('Unrecognized build override; review required')
    if 'image' in node:
        if not (node['image'].startswith(f'local/{service}:replay-') or re.fullmatch(r'local/' + re.escape(service) + r':git-[0-9a-f]{40}', node['image'])):
            raise ValueError('Unrecognized image override; review required')
        del node['image']
    if source is not None:
        node = result.setdefault('services', {}).setdefault(service, {})
        node.setdefault('build', {})['context'] = str(source)
        node['build'].setdefault('labels', {})['org.opencontainers.image.revision'] = image.rsplit('-', 1)[-1]
        node['image'] = image
    return result

def upload_proxy_environment(path):
    """Explicit host-secret migration; never include secret values in errors."""
    try:
        proxies = json.loads(Path(path).read_text())['proxies']
        expected = [('Lithium', '167.172.169.173', 8888), ('Helium', '31.56.85.170', 25288)]
        if len(proxies) != len(expected):
            raise ValueError()
        urls = []
        for item, (name, host, port) in zip(proxies, expected):
            parsed = urlsplit(item['url'])
            if (item['name'], parsed.scheme, parsed.hostname, parsed.port) != (name, 'http', host, port):
                raise ValueError()
            if parsed.username or parsed.password or parsed.path not in ('', '/') or parsed.query or parsed.fragment:
                raise ValueError()
            username, password = item.get('username'), item.get('password')
            credentials = ''
            if name == 'Helium':
                if not isinstance(username, str) or not username or not isinstance(password, str) or not password:
                    raise ValueError()
                credentials = quote(username, safe='') + ':' + quote(password, safe='') + '@'
            elif username or password:
                raise ValueError()
            urls.append(f'http://{credentials}{host}:{port}')
        return {'UNCIV_UPLOAD_PROXY': ','.join(urls)}
    except Exception:
        raise ValueError('Invalid host upload proxy secret; inspect protected file') from None


def apply_runtime_environment(config, service, environment):
    """Change only the authorized environment keys on a new config copy."""
    result = copy.deepcopy(config)
    if environment:
        result.setdefault('services', {}).setdefault(service, {}).setdefault('environment', {}).update(environment)
    return result

def acquire_lock(lock, seconds=300):
    deadline = time.monotonic() + seconds
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise TimeoutError('Release lock wait exceeded 300s; retry workflow')
            time.sleep(1)

@contextmanager
def termination_guard():
    def interrupted(signum, frame):
        raise InterruptedError('Deployment interrupted')
    previous = {sig: signal.signal(sig, interrupted) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)

def runtime(config):
    result = copy.deepcopy(config)
    for node in result['services'].values():
        node.pop('build', None)
        node.pop('image', None)
    return result

def validate_active(current, active, pointer, service, info):
    if runtime(current) != runtime(active):
        raise ValueError('Root/live runtime drift; reconcile before release')
    if pointer:
        saved = json.loads(Path(pointer['config']).read_text())
        if runtime(saved) != runtime(active) or pointer['image'] != info['Image']:
            raise ValueError('Active pointer/container drift')
        for key in ('build', 'image'):
            if current['services'][service].get(key) != saved['services'][service].get(key):
                raise ValueError('Root/active release pins drift')

def health(service, expected_image, runner=run, attempts=60, delay=2):
    deadline = time.monotonic() + 180
    for _ in range(attempts):
        if time.monotonic() >= deadline:
            break
        try:
            info = json.loads(runner('timeout', '--kill-after=2', '5', 'docker', 'inspect', service))[0]
            state = info['State']
            if info['Image'] == expected_image and state['Running'] and state.get('Health', {}).get('Status', 'healthy') == 'healthy':
                route = '/' if service == 'unciv-web' else '/health'
                with urllib.request.urlopen(f'http://127.0.0.1:{SERVICES[service]}{route}', timeout=3) as response:
                    if response.status == 200:
                        return
        except InterruptedError:
            raise
        except Exception:
            pass
        time.sleep(delay)
    raise RuntimeError(f'{service}: image/health verification failed')

def activate(compose, candidate, rollback, service, image, old_image, verifier=health):
    """Always attempt recovery after any recreate/verification failure."""
    try:
        compose(candidate, 'up', '-d', '--no-build', '--no-deps', service)
        verifier(service, image)
    except BaseException:
        compose(rollback, 'up', '-d', '--no-build', '--no-deps', service)
        verifier(service, old_image)
        raise

def deploy(service, sha, archive, upload_proxies_file=None):
    if service not in SERVICES or not re.fullmatch('[0-9a-f]{40}', sha):
        raise ValueError('Invalid service/SHA')
    if upload_proxies_file and service != 'unciv-game-service':
        raise ValueError('Upload proxy migration is game-service only')
    environment = upload_proxy_environment(upload_proxies_file) if upload_proxies_file else {}
    os.umask(0o077)
    root = COMPOSE_ROOT / service
    releases = RELEASE_ROOT / service
    releases.mkdir(parents=True, exist_ok=True)
    # One lock shared by all three repositories; held through rollback/health.
    with open(LOCK_PATH, 'w') as lock:
        acquire_lock(lock)
        release = releases / (sha + '-' + str(time.time_ns()))
        release.mkdir()
        source = release / 'source'
        source.mkdir()
        with tarfile.open(archive) as tar:
            if tar.pax_headers.get('comment') != sha:
                raise ValueError('Archive commit does not match requested SHA')
            # Python 3.10+ explicit check also rejects symlink traversal.
            for member in tar.getmembers():
                if member.name.startswith('/') or '..' in Path(member.name).parts or member.issym() or member.islnk() or member.isdev():
                    raise ValueError('Unsafe archive entry')
            tar.extractall(source)
        override = root / 'docker-compose.override.yml'
        original = override.read_bytes() if override.exists() else None
        migrate_override(json.loads(original), service) if original else None
        pointer_path = releases / "active.json"
        old_pointer = pointer_path.read_bytes() if pointer_path.exists() else None
        info = json.loads(run('docker', 'inspect', service))[0]
        old_image = info['Image']
        project = info['Config']['Labels']['com.docker.compose.project']
        def compose(config, *args):
            return run('timeout', '--kill-after=10', '180', 'docker', 'compose', '--project-directory', str(root), '-p', project, '-f', str(config), *args, cwd=root)
        # Never reset the dirty checkout. Save inventory/diff/config before any change.
        for name, args in [('status.txt', ('status', '--short')), ('tracked.patch', ('diff', 'HEAD', '--')), ('untracked.txt', ('ls-files', '--others', '--exclude-standard'))]:
            (release / name).write_text(run('git', '-c', f'safe.directory={root}', *args, cwd=root))
        for name in ('docker-compose.yml', 'docker-compose.override.yml', '.env'):
            path = root / name
            if path.exists():
                (release / (name + '.before')).write_bytes(path.read_bytes())
        write(release / 'container.before.json', info)
        current = json.loads(run('docker', 'compose', 'config', '--format', 'json', cwd=root))
        config_files = info['Config']['Labels'].get('com.docker.compose.project.config_files', '')
        active = current
        if config_files:
            args = []
            for filename in config_files.split(','):
                args.extend(['-f', filename])
            active = json.loads(run('docker', 'compose', '--project-directory', str(root), '-p', project, *args, 'config', '--format', 'json', cwd=root))
        validate_active(current, active, json.loads(old_pointer) if old_pointer else None, service, info)
        write(release / 'compose.before.json', current)
        if old_pointer:
            (release / 'active.before.json').write_bytes(old_pointer)
        rollback = copy.deepcopy(current)
        rollback['services'][service]['image'] = old_image
        rollback['services'][service].pop('build', None)
        rollback_path = release / 'rollback.json'
        write(rollback_path, rollback)
        candidate = apply_runtime_environment(current, service, environment)
        node = candidate['services'][service]
        build = node.setdefault('build', {})
        if isinstance(build, str):
            build = node['build'] = {'context': build}
        build['context'] = str(source)
        labels = build.setdefault('labels', {})
        labels['org.opencontainers.image.revision'] = sha
        node['image'] = f'local/{service}:git-{sha}'
        if node['image'] == current['services'][service].get('image'):
            raise ValueError('Requested SHA is already active; refusing to overwrite its rollback tag')
        candidate_path = release / 'compose.json'
        write(candidate_path, candidate)
        compose(candidate_path, 'config', '--quiet')
        print(f'Release inventory and protected build log: {release}', flush=True)
        with (release / 'build.log').open('w') as log:
            subprocess.run(['timeout', '--kill-after=20', '1500', 'docker', 'compose', '--project-directory', str(root), '-p', project, '-f', str(candidate_path), 'build', service], cwd=root, stdout=log, stderr=subprocess.STDOUT, check=True)
        image = json.loads(run('docker', 'image', 'inspect', node['image']))[0]
        if image['Config']['Labels'].get('org.opencontainers.image.revision') != sha:
            raise RuntimeError('Built revision mismatch')
        migrated = migrate_override(json.loads(original) if original else {}, service, source, node['image'])
        migrated = apply_runtime_environment(migrated, service, environment)
        # Signals become exceptions throughout the critical transaction. During
        # rollback ignore repeated termination requests so recovery can finish.
        with termination_guard():
            try:
                write(override, migrated)
                root_config = json.loads(run('docker', 'compose', 'config', '--format', 'json', cwd=root))
                if root_config != candidate:
                    raise ValueError('Candidate/root Compose disagreement')
                compose(candidate_path, 'up', '-d', '--no-build', '--no-deps', service)
                health(service, image['Id'])
                write(pointer_path, {'config': str(candidate_path), 'image': image['Id'], 'sha': sha})
                write(release / 'SUCCESS.json', {'sha': sha, 'image': image['Id'], 'previous_image': old_image, 'project': project,
                    'run_url': os.environ.get('ACTIONS_RUN_URL'), 'run_attempt': os.environ.get('ACTIONS_RUN_ATTEMPT')})
            except BaseException:
                for sig in (signal.SIGTERM, signal.SIGHUP):
                    signal.signal(sig, signal.SIG_IGN)
                if original is not None:
                    override.write_bytes(original)
                else:
                    override.unlink(missing_ok=True)
                if old_pointer is not None:
                    pointer_path.write_bytes(old_pointer)
                else:
                    pointer_path.unlink(missing_ok=True)
                compose(rollback_path, 'up', '-d', '--no-build', '--no-deps', service)
                health(service, old_image)
                raise
        print(f'Healthy release: {service} {sha}; rollback/config retained at {release}')

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('service', choices=SERVICES)
    parser.add_argument('sha')
    parser.add_argument('archive', type=Path)
    parser.add_argument('--upload-proxies-file', type=Path)
    args = parser.parse_args()
    try:
        deploy(args.service, args.sha, args.archive, args.upload_proxies_file)
    except Exception as error:
        # Compose stderr may contain interpolated secrets; do not dump it to CI.
        raise SystemExit(f'Deploy failed: {type(error).__name__}: {error if not isinstance(error, subprocess.CalledProcessError) else "command failed (inspect protected host inventory)"}')
