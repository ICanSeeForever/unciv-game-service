"""Offline native compatibility smoke; reads an existing archive, publishes nothing.

python scripts/smoke_custom_engine.py --custom-jar /tmp/UncivCustom.jar \
    --official-jar /tmp/Unciv.jar --archive /tmp/snapshot.tar.gz
Requires JDK in PATH and application dependencies. Download files separately.
"""
import argparse
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import settings
from app.game import engines, native_stats
from app.game.parser import encode_save
from app.routers.spectator import _decode_archive
from app.services.replay_artifacts import engine_revision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--custom-jar', required=True, type=Path)
    parser.add_argument('--official-jar', required=True, type=Path)
    parser.add_argument('--archive', required=True, type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='custom-engine-smoke-') as tmp:
        root = Path(tmp)
        settings.civ_path = tmp
        worker = engines.runtime(engines.CUSTOM)
        Path(worker._JAR).parent.mkdir(parents=True)
        shutil.copyfile(args.custom_jar, worker._JAR)
        native_stats._JAR = str(args.official_jar.resolve())
        native_stats._ENGINE_DIR = root / 'official-stats'
        native_stats._LIVE_MODS_DIR = root / 'official-mods'
        native_stats._CP = f'{native_stats._JAR}:{native_stats._ENGINE_DIR}'
        official = _decode_archive(args.archive)
        custom = copy.deepcopy(official)
        custom['version'] = {'number': 5, 'createdWith': {'text': '5.0.4-custom', 'number': 1289}}
        custom.setdefault('gameParameters', {})['greatPersonPointsInCities'] = True
        report = []
        try:
            for variant, save in [(engines.CUSTOM, custom), (engines.OFFICIAL, official), (engines.CUSTOM, custom)]:
                result = native_stats.compute_income_native(encode_save(save))
                report.append({'engine': variant, 'civs': len(result or {}),
                               'ready': result is not None, 'revision': engine_revision(variant)})
            print(json.dumps(report, indent=2))
            assert all(row['ready'] and row['civs'] for row in report), 'Native smoke failed'
            assert report[0] == report[2], 'Alternating engines changed custom result'
            assert report[0]['revision'] != report[1]['revision']
        finally:
            for runtime in (worker, native_stats):
                with runtime._daemon_lock:
                    runtime._kill_daemon()


if __name__ == '__main__':
    main()
