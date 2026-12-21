"""Lazy replay artifacts. One native lane, bounded admission, no external broker.

Cache bytes are compressed and identity-neutral. Callers must authorize each request
and attach identity fields after decoding. Failed native builds are never persisted.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
import zlib
from functools import partial, lru_cache

from app.config import settings

SCHEMA = 'spectator-v2'
log = logging.getLogger(__name__)


class Busy(RuntimeError):
    pass


class Lane:
    def __init__(self, workers=1, capacity=16):
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='replay')
        self.capacity = max(workers, capacity)
        self.pending = 0

    async def run(self, fn, *args, **kwargs):
        # No await between checking and reserving. Cancellation does not release a
        # running thread's slot; only completion of the underlying future does.
        if self.pending >= self.capacity:
            raise Busy('Replay preparation queue is full')
        self.pending += 1
        try:
            future = asyncio.get_running_loop().run_in_executor(self.executor, partial(fn, *args, **kwargs))
        except BaseException:
            self.pending -= 1
            raise
        future.add_done_callback(lambda _: setattr(self, 'pending', self.pending - 1))
        return await asyncio.shield(future)


io_lane = Lane(2, settings.replay_queue_size)
native_lane = Lane(1, settings.replay_queue_size)


def _hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


@lru_cache(maxsize=8)
def _settled_jar_digest(path: str, signature: tuple) -> str:
    return _hash_file(Path(path))


def file_digest(path: Path) -> str:
    # The 56 MiB runtime JAR dominates warm request hashing. Cache ONLY settled
    # JARs, with inode/device + ctime + mtime + size, never arbitrary save/rules
    # files. Rehash recent writes: some filesystems alias rapid same-size writes
    # within a timestamp tick. ctime cannot be restored by ordinary utime().
    if path.suffix.lower() == '.jar':
        st = path.stat()
        age = time.time_ns() - max(st.st_ctime_ns, st.st_mtime_ns)
        if age > 2_000_000_000:
            signature = (st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns, st.st_mtime_ns)
            return _settled_jar_digest(str(path), signature)
    return _hash_file(path)


def engine_revision(engine_variant="official") -> str:
    """Hash the actual selected rules, wrappers and JAR, not gzip timestamps."""
    from app.game.engines import runtime
    ns = runtime(engine_variant)
    h = hashlib.sha256((SCHEMA + ":" + engine_variant).encode())
    jar = Path(ns._JAR)
    h.update((file_digest(jar) if jar.is_file() else 'missing-jar').encode())
    for wrapper in sorted(ns._SRC_DIR.glob('*.java')):
        h.update(file_digest(wrapper).encode())
    names = set(ns._MOD_NAMES)
    bundled = ns._SRC_DIR / 'mods'
    if bundled.exists():
        names.update(p.name for p in bundled.iterdir() if p.is_dir())
    for name in sorted(names):
        installed = ns._ENGINE_DIR / 'mods' / name
        root = ns._live_mod_dir(name) or (installed if installed.exists() else bundled / name)
        h.update(name.encode())
        for p in sorted((root / 'jsons').rglob('*.json')):
            h.update(str(p.relative_to(root)).encode())
            h.update(file_digest(p).encode())
    return h.hexdigest()


def _optional_unlink(path: Path) -> None:
    """Cache cleanup cannot turn an otherwise valid response into a failure."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        log.debug("Replay cache cleanup unavailable: %s", path, exc_info=True)


class ArtifactCache:
    def __init__(self, directory='', memory_bytes=0, disk_bytes=0):
        self.directory = Path(directory) if directory else None
        self.memory_bytes = max(0, memory_bytes)
        self.disk_bytes = max(0, disk_bytes)
        self.memory = OrderedDict()
        self.size = 0
        self.lock = threading.Lock()
        self.flights = {}
        self.hits = self.misses = 0
        self.pruned = False

    def _remember(self, key, blob):
        old = self.memory.pop(key, b'')
        self.size -= len(old)
        if len(blob) <= self.memory_bytes:
            self.memory[key] = blob
            self.size += len(blob)
        while self.size > self.memory_bytes:
            _, old = self.memory.popitem(last=False)
            self.size -= len(old)

    def _read(self, key):
        with self.lock:
            if not self.pruned and self.directory:
                try:
                    files = sorted(self.directory.glob('*.json.gz'), key=lambda p: p.stat().st_mtime_ns)
                    total = sum(p.stat().st_size for p in files)
                    for p in files:
                        if total <= self.disk_bytes:
                            break
                        total -= p.stat().st_size
                        p.unlink(missing_ok=True)
                    # Single API process owns this directory. Remove remnants of
                    # interrupted atomic writes before admitting the first job.
                    for p in self.directory.glob('.artifact-*'):
                        p.unlink(missing_ok=True)
                    self.pruned = True
                except OSError:
                    pass  # disk cache is optional; compute on an I/O failure
            blob = self.memory.get(key)
            if blob is not None:
                self.memory.move_to_end(key)
            elif self.directory and self.disk_bytes:
                path = self.directory / (key + '.json.gz')
                try:
                    if path.stat().st_size <= self.disk_bytes:
                        blob = path.read_bytes()
                        os.utime(path, None)
                except OSError:
                    pass
            if blob is None:
                return None
            try:
                result = json.loads(gzip.decompress(blob))
            except (OSError, EOFError, ValueError, zlib.error):
                self.size -= len(self.memory.pop(key, b''))
                if self.directory:
                    _optional_unlink(self.directory / (key + '.json.gz'))
                return None
            self._remember(key, blob)
            return result

    def _write(self, key, value):
        blob = gzip.compress(json.dumps(value, separators=(',', ':'), ensure_ascii=False).encode(), mtime=0)
        with self.lock:
            self._remember(key, blob)
            if not self.directory or not self.disk_bytes:
                return
            tmp = None
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                files = sorted(self.directory.glob('*.json.gz'), key=lambda p: p.stat().st_mtime_ns)
                total = sum(p.stat().st_size for p in files)
                # Enforce the configured quota even after it was lowered on restart.
                budget = self.disk_bytes - min(len(blob), self.disk_bytes)
                for p in files:
                    if total <= budget:
                        break
                    total -= p.stat().st_size
                    p.unlink(missing_ok=True)
                if len(blob) > self.disk_bytes:
                    return
                with tempfile.NamedTemporaryFile(dir=self.directory, prefix='.artifact-', delete=False) as f:
                    tmp = Path(f.name)
                    f.write(blob)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.directory / (key + '.json.gz'))
            except OSError:
                log.warning('Replay disk cache unavailable; serving computed artifact', exc_info=True)
            finally:
                if tmp:
                    _optional_unlink(tmp)

    async def get(self, identity, build, lane=native_lane):
        key = hashlib.sha256(identity.encode()).hexdigest()
        deadline = asyncio.get_running_loop().time() + settings.replay_wait_seconds
        task = self.flights.get(key)
        if task is None:
            # A cache read decodes compressed bytes into a caller-owned tree.
            # Return it directly: deepcopy here traverses the entire map twice.
            # In-flight builds still need independent copies for every waiter.
            value = await asyncio.wait_for(io_lane.run(self._read, key),
                                           settings.replay_wait_seconds)
            if value is not None:
                self.hits += 1
                return value
            # Another request may have started preparation while we read.
            task = self.flights.get(key)
        if task is None:
            if len(self.flights) >= max(1, settings.replay_queue_size):
                raise Busy('Replay artifact queue is full')
            async def prepare():
                value = await io_lane.run(self._read, key)
                if value is not None:
                    self.hits += 1
                    return value
                self.misses += 1
                value = await lane.run(build)
                if value.get('nativeStatus') != 'unavailable':
                    await io_lane.run(self._write, key, value)
                return value
            task = asyncio.create_task(prepare())
            self.flights[key] = task
            def done(f):
                self.flights.pop(key, None)
                if not f.cancelled():
                    f.exception()  # retrieve even when every waiter disconnected
            task.add_done_callback(done)
        # Each caller owns its returned dict: personalization never mutates shared jobs.
        remaining = max(0, deadline - asyncio.get_running_loop().time())
        value = await asyncio.wait_for(asyncio.shield(task), remaining)
        import copy
        return await io_lane.run(copy.deepcopy, value)


artifacts = ArtifactCache(settings.replay_cache_dir, settings.replay_cache_memory_bytes,
                          settings.replay_cache_disk_bytes)


class StagedArtifacts:
    """One bounded job, two readiness futures, no retained GameInfo/session.

    Client cancellation only abandons its wait. The admitted worker drains details
    and releases its lane; completed futures are removed. A failed details export
    preserves the independently cached core and can be retried by a later request.
    All storage uses ArtifactCache's existing byte quotas, revision keys and pruning.
    """
    def __init__(self, cache):
        self.cache = cache
        self.flights = {}

    async def get(self, identity, part, build):
        import copy
        loop = asyncio.get_running_loop()
        deadline = loop.time() + settings.replay_wait_seconds
        keys = {p: hashlib.sha256(f"{identity}:{p}".encode()).hexdigest()
                for p in ("core", "full")}
        wanted = "core" if part == "core" else "full"
        job = self.flights.get(identity)
        if job is None or wanted == "core":
            value = await asyncio.wait_for(io_lane.run(self.cache._read, keys[wanted]),
                                           settings.replay_wait_seconds)
            if value is not None:
                return value
            if wanted == "core":
                value = await asyncio.wait_for(io_lane.run(self.cache._read, keys["full"]),
                                               max(0, deadline - loop.time()))
                if value is not None:
                    value["detailsStatus"] = "ready"
                    return value
            job = self.flights.get(identity)
        if job is None:
            if len(self.flights) >= max(1, settings.replay_queue_size):
                raise Busy("Replay staged queue is full")
            core = loop.create_future()
            # Retrieve failure even if all HTTP waiters disconnected.
            core.add_done_callback(lambda f: None if f.cancelled() else f.exception())

            def publish(value):
                if value.get("nativeStatus") != "ready":
                    raise RuntimeError("Native core unavailable")
                self.cache._write(keys["core"], value)
                def ready():
                    if not core.done():
                        core.set_result(value)
                loop.call_soon_threadsafe(ready)

            async def prepare():
                try:
                    value = await native_lane.run(build, publish)
                    if value.get("nativeStatus") != "ready":
                        raise RuntimeError("Native details unavailable")
                    await io_lane.run(self.cache._write, keys["full"], value)
                    return value
                except BaseException as exc:
                    if not core.done():
                        core.set_exception(exc)
                    raise
                finally:
                    if not core.done():
                        core.set_exception(RuntimeError("Native core was not published"))
            task = asyncio.create_task(prepare())
            job = (core, task)
            self.flights[identity] = job
            def done(f):
                self.flights.pop(identity, None)
                if not f.cancelled():
                    f.exception()
            task.add_done_callback(done)
        future = job[0] if wanted == "core" else job[1]
        value = await asyncio.wait_for(asyncio.shield(future), max(0, deadline - loop.time()))
        return await io_lane.run(copy.deepcopy, value)


staged_artifacts = StagedArtifacts(artifacts)
