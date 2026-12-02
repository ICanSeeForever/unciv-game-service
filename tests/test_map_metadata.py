"""Both metadata APIs expose the actual tileMap parameters, not templates."""
import asyncio
from copy import deepcopy
from unittest.mock import AsyncMock, patch

import pytest

from app.routers import games

GAME_ID = "b31fed1d-c7bd-4020-8c33-4bd975ca90d0"
MAP = {"shape": "Rectangular", "type": "Archipelago", "worldWrap": True,
       "mapSize": {"name": "Custom", "radius": 0, "width": 74, "height": 46}}


@pytest.mark.parametrize("tile_map,expected", [
    ({"mapParameters": MAP}, MAP),
    ({"mapParameters": {"type": "Pangaea", "mapSize": {"radius": 21}}},
     {"type": "Pangaea", "mapSize": {"radius": 21}}),
    ({}, {}), (None, {}), ({"mapParameters": None}, {}),
])
def test_info_and_snapshot_extract_actual_map_parameters(tile_map, expected):
    save = {"tileMap": tile_map, "turns": 37, "civilizations": [],
            "gameParameters": {"mapParameters": {"type": "WRONG_TEMPLATE"}}}
    original = deepcopy(save)
    with patch.object(games, "get_save_dict", AsyncMock(return_value=save)) as fetch, \
            patch.object(games, "get_file_created_at", return_value=None):
        info = asyncio.run(games.game_info(GAME_ID, host="https://example.test"))
    fetch.assert_awaited_once_with(GAME_ID, "https://example.test")
    snapshot = games._extract_snapshot(save)
    assert info["map_parameters"] == snapshot["map_parameters"] == expected
    assert info["turns"] == snapshot["turns"] == 37
    assert save == original


def test_legacy_save_without_tile_map_still_extracts():
    with patch.object(games, "get_save_dict", AsyncMock(return_value={})), \
            patch.object(games, "get_file_created_at", return_value=None):
        assert asyncio.run(games.game_info(GAME_ID, host=None))["map_parameters"] == {}
    assert games._extract_snapshot({})["map_parameters"] == {}
