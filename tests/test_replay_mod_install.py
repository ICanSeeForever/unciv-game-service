"""Additional replay rulesets must survive every iron installation path."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from app.game import native_stats as n

class ReplayModInstallTests(unittest.TestCase):
    def test_extra_ruleset_installed_with_live_clone_and_fallbacks(self):
        for mode in ('live', 'github', 'bundled'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                source, engine, live = root/'source', root/'engine', root/'live'
                for mod in ('RekMOD', 'RekMOD iron'):
                    folder = source/'mods'/mod/'jsons'
                    folder.mkdir(parents=True)
                    (folder/'marker').write_text(mod)
                live.mkdir()
                (live/'live-marker').write_text('live')
                with patch.object(n, '_SRC_DIR', source), patch.object(n, '_ENGINE_DIR', engine), \
                     patch.object(n, '_live_mod_dir', side_effect=lambda name: live if mode=='live' and name=='RekMOD iron' else None), \
                     patch.object(n, '_clone_engine_mod', return_value=mode=='github'):
                    n._install_engine_mod()
                self.assertEqual((engine/'mods'/'RekMOD'/'jsons'/'marker').read_text(), 'RekMOD')
                if mode == 'live':
                    self.assertTrue((engine/'mods'/'RekMOD iron'/'live-marker').exists())
                if mode == 'bundled':
                    self.assertTrue((engine/'mods'/'RekMOD iron'/'jsons'/'marker').exists())

if __name__ == '__main__':
    unittest.main()


def test_cold_replay_uses_bundled_rules_without_network(tmp_path, monkeypatch):
    source = tmp_path / 'source'
    for mod in n._MOD_NAMES:
        folder = source / 'mods' / mod / 'jsons'
        folder.mkdir(parents=True)
        (folder / 'Nations.json').write_text(mod)
    monkeypatch.setattr(n, '_SRC_DIR', source)
    monkeypatch.setattr(n, '_ENGINE_DIR', tmp_path / 'engine')
    monkeypatch.setattr(n, '_LIVE_MODS_DIR', tmp_path / 'missing-live')
    with patch.object(n, '_clone_engine_mod', side_effect=AssertionError('network on replay path')) as clone:
        n._install_engine_mod()
        clone.assert_not_called()
    for mod in n._MOD_NAMES:
        assert (n._ENGINE_DIR / 'mods' / mod / 'jsons' / 'Nations.json').read_text() == mod
