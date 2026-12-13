"""Starting positions include every existing unique settler, before cities exist."""
import pytest
from app.services.map_checker import check_map


@pytest.mark.parametrize("name,slot", [
    ("Settler", "civilianUnit"),
    ("Ranchero", "civilianUnit"),
    ("Aahkyayhkya Sai", "civilianUnit"),
    ("Pioneer", "militaryUnit"),
])
def test_unique_settler_start_counts_towards_duel_checks(name, slot):
    tiles = [
        {"position": {"x": x, "y": y}, "baseTerrain": "Plains"}
        for x in range(-4, 15) for y in range(-4, 5)
    ]
    for tile in tiles:
        pos = tile["position"]
        if pos == {"x": 0, "y": 0}:
            tile[slot] = {"name": name, "owner": "Burma"}
        elif pos == {"x": 10, "y": 0}:
            tile["civilianUnit"] = {"name": "Settler", "owner": "Rome"}
    save = {
        "gameParameters": {"players": [
            {"playerType": "Human", "chosenCiv": civ} for civ in ("Burma", "Rome")
        ]},
        "civilizations": [{"civName": civ} for civ in ("Burma", "Rome")],
        "tileMap": {"tileList": tiles},
    }
    kwargs = dict(min_distance=5, max_distance=20, min_luxuries=0,
                  min_unique_luxuries=0, min_land_per_player=0, max_land_per_player=1000)
    result = check_map(save, **kwargs)
    assert result.ok, result.issues
    assert result.details["players"] == 2
    assert result.details["distances"]["min"] == 10
    tiles[0]["naturalWonder"] = "El Dorado"
    result = check_map(save, **kwargs)
    assert not result.ok
    assert result.details["duel_banned_wonders"] == ["El Dorado"]
