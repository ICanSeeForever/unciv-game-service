"""Synthetic warm-artifact microbenchmark, not an HTTP/production claim.
Run from checkout root with service requirements installed.
"""
import asyncio
import copy
import json
from statistics import median
from time import perf_counter
from app.services.replay_artifacts import ArtifactCache, io_lane

# Representative nested geometry payload; no private game data.
value = {'nativeStatus': 'ready', 'tiles': [
    {'x': i % 100, 'y': i // 100, 'baseTerrain': 'Grassland',
     'terrainFeatures': ['Forest'], 'resource': 'Iron', 'resourceAmount': 2,
     'improvement': 'Mine', 'exploredBy': ['Rome', 'Greece', 'Egypt'],
     'realYield': {'food': 2, 'production': 3},
     'realYieldWithoutResource': {'food': 2, 'production': 1}}
    for i in range(4000)], 'civStats': {'Rome': {'gold': 3}}}

async def main():
    import hashlib
    cache = ArtifactCache(memory_bytes=4*1024*1024)
    key = hashlib.sha256(b'bench').hexdigest()
    cache._write(key, value)
    before, after = [], []
    # Old warm path: decompress/parse on lane, then deepcopy on lane.
    # New warm path: exactly one caller-owned decompress/parse on lane.
    for _ in range(31):
        start = perf_counter()
        parsed = await io_lane.run(cache._read, key)
        old = await io_lane.run(copy.deepcopy, parsed)
        before.append((perf_counter()-start)*1000)
        start = perf_counter()
        new = await cache.get('bench', lambda: None)
        after.append((perf_counter()-start)*1000)
        assert old == new == value
    print(json.dumps({'fixture_json_bytes': len(json.dumps(value).encode()),
                      'samples': 30, 'old_warm_ms_median': median(before[1:]),
                      'new_warm_ms_median': median(after[1:]),
                      'note': 'synthetic artifact cache only, no archive/hash/ACL/HTTP'}, indent=2))

asyncio.run(main())
