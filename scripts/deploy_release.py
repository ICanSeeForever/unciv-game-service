#!/usr/bin/env python3
"""Exact-commit Compose release; run as root on the deployment host (stdlib only)."""
import argparse
import copy
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import time
import urllib.request

COMPOSE_ROOT = Path('/var/docker/compose')
RELEASE_ROOT = Path('/var/docker/releases/actions')
LOCK_PATH = Path('/var/lock/unciv-actions-release.lock')

SERVICES = {'unciv-core-service': 8087, 'unciv-game-service': 8085, 'unciv-web': 8089}

def run(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True, stderr=subprocess.PIPE)

def write(path, obj):
    path.write_text(json.dumps(obj, indent=2) + '\n')

def migrate_override(obj, service):
    """Remove only the emergency replay pins. Unknown pins fail closed."""
    result = copy.deepcopy(obj)
    node = result.get('services', {}).get(service, {})
    build = node.get('build')
    if isinstance(build, dict) and 'context' in build:
        if not build['context'].startswith('/var/docker/releases/replay-20261201/'):
            raise ValueError('Unrecognized build context override; review required')
        del build['context']
        if not build:
            del node['build']
    elif build is not None and not isinstance(build, dict):
        raise ValueError('Unrecognized build override; review required')
    if 'image' in node:
        if not node['image'].startswith(f'local/{service}:replay-'):
            raise ValueError('Unrecognized image override; review required')
        del node['image']
    return result

def health(service, expected_image, runner=run, attempts=60, delay=2):
    for _ in range(attempts):
        try:
            info = json.loads(runner('docker', 'inspect', service))[0]
            state = info['State']
            if info['Image'] == expected_image and state['Running'] and state.get('Health', {}).get('Status', 'healthy') == 'healthy':
                route = '/' if service == 'unciv-web' else '/health'
                with urllib.request.urlopen(f'http://127.0.0.1:{SERVICES[service]}{route}', timeout=3) as response:
                    if response.status == 200:
                        return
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

def deploy(service, sha, archive):
    if service not in SERVICES or not re.fullmatch('[0-9a-f]{40}', sha):
        raise ValueError('Invalid service/SHA')
    os.umask(0o077)
    root = COMPOSE_ROOT / service
    releases = RELEASE_ROOT / service
    releases.mkdir(parents=True, exist_ok=True)
    # One lock shared by all three repositories; held through rollback/health.
    with open(LOCK_PATH, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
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
        migrated = migrate_override(json.loads(original), service) if original else None
        info = json.loads(run('docker', 'inspect', service))[0]
        old_image = info['Image']
        project = info['Config']['Labels']['com.docker.compose.project']
        def compose(config, *args):
            return run('docker', 'compose', '--project-directory', str(root), '-p', project, '-f', str(config), *args, cwd=root)
        # Never reset the dirty checkout. Save inventory/diff/config before any change.
        for name, args in [('status.txt', ('status', '--short')), ('tracked.patch', ('diff', 'HEAD', '--')), ('untracked.txt', ('ls-files', '--others', '--exclude-standard'))]:
            (release / name).write_text(run('git', '-c', f'safe.directory={root}', *args, cwd=root))
        for name in ('docker-compose.yml', 'docker-compose.override.yml', '.env'):
            path = root / name
            if path.exists():
                (release / (name + '.before')).write_bytes(path.read_bytes())
        write(release / 'container.before.json', info)
        current = json.loads(run('docker', 'compose', 'config', '--format', 'json', cwd=root))
        write(release / 'compose.before.json', current)
        rollback = copy.deepcopy(current)
        rollback['services'][service]['image'] = old_image
        rollback['services'][service].pop('build', None)
        rollback_path = release / 'rollback.json'
        write(rollback_path, rollback)
        candidate = copy.deepcopy(current)
        node = candidate['services'][service]
        build = node.setdefault('build', {})
        if isinstance(build, str):
            build = node['build'] = {'context': build}
        build['context'] = str(source)
        labels = build.setdefault('labels', {})
        labels['org.opencontainers.image.revision'] = sha
        node['image'] = f'local/{service}:git-{sha}'
        candidate_path = release / 'compose.json'
        write(candidate_path, candidate)
        compose(candidate_path, 'config', '--quiet')
        run('timeout', '1500', 'docker', 'compose', '--project-directory', str(root), '-p', project, '-f', str(candidate_path), 'build', service, cwd=root)
        image = json.loads(run('docker', 'image', 'inspect', node['image']))[0]
        if image['Config']['Labels'].get('org.opencontainers.image.revision') != sha:
            raise RuntimeError('Built revision mismatch')
        activate(compose, candidate_path, rollback_path, service, image['Id'], old_image)
        # Commit migration only after verified activation. Runtime config remains in
        # release/compose.json; preserve ALL other operational override settings.
        try:
            if migrated is not None:
                temporary = root / '.docker-compose.override.actions.tmp'
                write(temporary, migrated)
                temporary.replace(override)
            write(release / 'SUCCESS.json', {'sha': sha, 'image': image['Id'], 'previous_image': old_image, 'project': project})
        except BaseException:
            if original is not None:
                override.write_bytes(original)
            compose(rollback_path, 'up', '-d', '--no-build', '--no-deps', service)
            health(service, old_image)
            raise
        print(f'Healthy release: {service} {sha}; rollback/config retained at {release}')

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('service', choices=SERVICES)
    parser.add_argument('sha')
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    try:
        deploy(args.service, args.sha, args.archive)
    except Exception as error:
        # Compose stderr may contain interpolated secrets; do not dump it to CI.
        raise SystemExit(f'Deploy failed: {type(error).__name__}: {error if not isinstance(error, subprocess.CalledProcessError) else "command failed (inspect protected host inventory)"}')
