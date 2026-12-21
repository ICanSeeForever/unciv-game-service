"""Opt-in real JAR smoke against an isolated loopback sink, never a game server.

DUEL_TEST_JAR=/path/to/exact/Unciv.jar python -m pytest -q
    tests/native/test_duel_publish_integration.py
No account, public save, player notification or production write is involved.
"""
import asyncio
import base64
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading

import pytest

from app.services.duel_wonder_staging import DuelStagedGenerator
from app.services.duel_wonder_policy import DuelWonderRetry, SOURCE_ORDER
from app.services.creation_publish import publish_final_game


JAR = os.environ.get("DUEL_TEST_JAR")
pytestmark = pytest.mark.skipif(not JAR, reason="opt-in exact native JAR fixture")


def decode(payload):
    return json.loads(gzip.decompress(base64.b64decode(payload)).decode())


@pytest.mark.parametrize("ruleset", os.environ.get("DUEL_TEST_RULESETS", "Civ V - Gods & Kings").split("|"))
def test_no_upload_before_validation_then_exact_final_save_and_preview(tmp_path, ruleset):
    calls = []
    class Sink(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_GET(self):
            calls.append(("GET", self.path, b""))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")
        def do_PUT(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            calls.append(("PUT", self.path, raw))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")
    sink = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
    thread = threading.Thread(target=sink.serve_forever, daemon=True)
    thread.start()
    config = {
        "gameParameters": {
            "difficulty": "Prince", "speed": "Standard",
            "baseRuleset": ruleset, "numberOfCityStates": 0,
            "isOnlineMultiplayer": True, "noBarbarians": True,
            "multiplayerServerUrl": f"http://127.0.0.1:{sink.server_port}",
            "players": [
                {"chosenCiv": "Rome", "playerType": "Human", "playerId": "00000000-0000-0000-0000-000000000001"},
                {"chosenCiv": "Egypt", "playerType": "Human", "playerId": "00000000-0000-0000-0000-000000000002"},
            ],
        },
        "mapParameters": {"type": "Pangaea", "shape": "Rectangular", "baseRuleset": ruleset,
            "mapSize": {"name": "Custom", "radius": 15, "width": 44, "height": 28},
            "worldWrap": True, "noNaturalWonders": False},
        "serverPassword": "isolated-test-password",
    }
    async def scenario():
        async with DuelStagedGenerator(jar_path=JAR) as generator:
            for seed in range(982, 1012):
                stage = await generator.stage(config, seed=seed)
                assert calls == [], "staging must not even authenticate"
                try:
                    await stage.replace_wonders()
                except DuelWonderRetry:
                    assert calls == [], "failed replacement must never upload"
                    continue
                assert calls == []
                final = await stage.finalize()
                assert calls == [], "native initialization/roundtrip must not upload"
                final_wonders = [(t.get("naturalWonder"), t.get("position"))
                                 for t in final.save_dict["tileMap"]["tileList"]
                                 if t.get("naturalWonder")]
                assert not any(name in SOURCE_ORDER for name, _ in final_wonders)
                actual = await publish_final_game(
                    str(generator.root / "engine.jar"), config, final)
                assert actual == final.game_id
                uploads = [(path, body) for method, path, body in calls if method == "PUT"]
                assert [path for path, _ in uploads] == [
                    "/files/" + actual, "/files/" + actual + "_Preview"]
                saved, preview = (decode(body) for _, body in uploads)
                assert saved["gameId"] == preview["gameId"] == actual
                assert saved == decode(final.save_text)
                assert preview == decode(final.preview_text)
                assert [(t.get("naturalWonder"), t.get("position"))
                        for t in saved["tileMap"]["tileList"] if t.get("naturalWonder")] == final_wonders
                assert saved["gameParameters"] == preview["gameParameters"]
                assert "_duelStaging" not in saved and "admin_log" not in saved
                assert preview["civilizations"] == decode(final.preview_text)["civilizations"]
                return
            pytest.fail("No valid map after bounded isolated attempts")
    try:
        asyncio.run(scenario())
    finally:
        sink.shutdown()
        sink.server_close()
        thread.join(timeout=3)
