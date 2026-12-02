"""Optional custom-engine registry. No mutation of the official runtime/settings.

Provenance is per UUID, independent of user-facing names or replay cache lifetime.
Unknown custom versions and damaged provenance fail closed.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
from pathlib import Path
import threading
from uuid import UUID

from app.config import settings

OFFICIAL = 'official'
CUSTOM = 'custom-5.0.4'
CUSTOM_SHA256 = '2a8675236d1f8980268d407d5b9f6adcfaaef6018508315216c629ec7658d8a3'
CUSTOM_URL = 'https://github.com/ICanSeeForever/Unciv/releases/download/5.0.4-custom/UncivCustom.jar'
_lock = threading.Lock()
_runtimes = {}


def engine_root() -> Path:
    return Path(settings.civ_path) / 'engines' / CUSTOM


def validate_variant(variant: str, jar_url: str | None = None) -> None:
    if variant not in (OFFICIAL, CUSTOM):
        raise ValueError(f'Unsupported engine_variant: {variant}')
    if variant == CUSTOM:
        if settings.launcher_type != 'local':
            raise ValueError('Custom engine requires the local launcher')
        if jar_url is not None and jar_url != CUSTOM_URL:
            raise ValueError('Custom engine jar_url is not allowlisted')
    elif jar_url and ('UncivCustom' in jar_url or '5.0.4-custom' in jar_url):
        raise ValueError('Custom JAR requires engine_variant=custom-5.0.4')


def _provenance_path(game_id: str) -> Path:
    return Path(settings.civ_path) / 'engine-provenance' / (str(UUID(str(game_id))) + '.json')


def record_engine(game_id: str, variant: str) -> None:
    validate_variant(variant)
    path = _provenance_path(game_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Creation is serialized; atomic publication survives restart/read races.
    tmp = path.with_suffix('.tmp')
    with tmp.open('w') as stream:
        json.dump({'engine_variant': variant}, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp, path)


def variant_for_save(save: dict, game_id: str | None = None) -> str:
    game_id = save.get('gameId') or game_id
    provenance = None
    if game_id:
        try:
            path = _provenance_path(game_id)
        except ValueError:
            path = None  # legacy fixtures/imports may have non-UUID identifiers
        if path is not None and path.exists():
            provenance = json.loads(path.read_text())['engine_variant']
            if provenance not in (OFFICIAL, CUSTOM):
                raise ValueError('Unsupported persisted game engine')
    # Unciv Version is serialized as a structured object, old saves as a string.
    version = json.dumps(save.get('version', ''), sort_keys=True)
    marked_custom = 'custom' in version.lower()
    if marked_custom and '5.0.4-custom' not in version:
        raise ValueError('Unsupported custom save version')
    if marked_custom:
        return CUSTOM  # imports and pre-provenance games remain identifiable
    info = save.get('version')
    if isinstance(info, dict):
        compatibility = info.get('number', 0)
        created = info.get('createdWith', {})
        text = created.get('text', '') if isinstance(created, dict) else str(created)
        # An immutable historical official snapshot wins over a UUID's newer
        # creation provenance. Compat5 cannot be processed by the official jar.
        if isinstance(compatibility, (int, float)) and compatibility >= 5:
            if provenance == CUSTOM:
                return CUSTOM
            raise ValueError('Unidentified compatibility-5 engine; official fallback prohibited')
        if re.fullmatch(r'\d+\.\d+\.\d+(?:-patch\d+)?', text):
            return OFFICIAL
    return provenance or OFFICIAL


def runtime(variant: str):
    from app.game import native_stats
    if variant == OFFICIAL:
        return native_stats
    if variant != CUSTOM:
        raise ValueError('Unsupported native engine')
    root = engine_root()
    with _lock:
        key = str(root)
        if key not in _runtimes:
            # Instantiate the existing native worker in a separate module namespace:
            # locks, caches, JVM, readiness and all paths are private to this engine.
            spec = importlib.util.spec_from_file_location('app.game._custom_native_stats', native_stats.__file__)
            worker = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(worker)
            worker._ENGINE_VARIANT = CUSTOM
            worker._ENGINE_DIR = root / 'stats'
            worker._JAR = str(root / 'UncivCustom.jar')
            worker._LIVE_MODS_DIR = root / 'mods'
            worker._CP = f'{worker._JAR}:{worker._ENGINE_DIR}'
            _runtimes[key] = worker
        return _runtimes[key]
