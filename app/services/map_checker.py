"""Map quality check — ported from civ_bot /tiles command."""
import statistics
from collections import defaultdict
from dataclasses import dataclass, field

from app.config import settings
from app.game.static_data import get_city_states, get_luxuries, get_marine_civs


# Природные чудеса, недопустимые на дуэльных (2 игрока) картах: слишком сильно
# ломают баланс 1-на-1. Если хоть одно есть на любом тайле — карту рестартим.
# Поле на тайле — tile["naturalWonder"] (одиночная строка), см. цикл ниже.
_DUEL_BANNED_WONDERS = frozenset({"El Dorado", "Fountain of Youth"})


@dataclass
class MapCheckResult:
    ok: bool
    issues: list[str] = field(default_factory=list)
    details: dict = field(default_factory=dict)
    issues_en: list[str] = field(default_factory=list)


def _hex_distance(pos1: dict, pos2: dict, map_width: int = 0) -> int:
    dx = pos2["x"] - pos1["x"]
    dy = pos2["y"] - pos1["y"]
    d = max(abs(dx), abs(dy), abs(dx - dy))
    if map_width > 0:
        for wdx, wdy in [(dx + map_width, dy - map_width), (dx - map_width, dy + map_width)]:
            d = min(d, max(abs(wdx), abs(wdy), abs(wdx - wdy)))
    return d


def _neighbors(x: int, y: int) -> list[tuple[int, int]]:
    return [
        (x + 1, y), (x - 1, y),
        (x, y + 1), (x, y - 1),
        (x + 1, y + 1), (x - 1, y - 1),
    ]


def _tile_at(nx: int, ny: int, tiles_dict: dict, map_width: int) -> dict | None:
    """Look up tile at (nx, ny), trying wrap-adjusted coordinates if needed."""
    tile = tiles_dict.get((nx, ny))
    if tile is None and map_width > 0:
        tile = tiles_dict.get((nx + map_width, ny - map_width))
        if tile is None:
            tile = tiles_dict.get((nx - map_width, ny + map_width))
    return tile


def _neighbor_exists(nx: int, ny: int, tiles_dict: dict, map_width: int) -> bool:
    if (nx, ny) in tiles_dict:
        return True
    if map_width > 0:
        if (nx + map_width, ny - map_width) in tiles_dict:
            return True
        if (nx - map_width, ny + map_width) in tiles_dict:
            return True
    return False


def _find_boundary_tiles(tiles_dict: dict, map_width: int) -> set[tuple[int, int]]:
    """Return tiles that border a real (non-wrapping) map edge."""
    boundary: set[tuple[int, int]] = set()
    for (x, y) in tiles_dict:
        for nx, ny in _neighbors(x, y):
            if not _neighbor_exists(nx, ny, tiles_dict, map_width):
                boundary.add((x, y))
                break
    return boundary


def check_map(
    file_dict: dict,
    *,
    min_distance: int | None = None,
    max_distance: int | None = None,
    min_luxuries: int | None = None,
    min_unique_luxuries: int | None = None,
    min_land_per_player: int | None = None,
    max_land_per_player: int | None = None,
    legacy_duel_wonder_ban: bool = True,
) -> MapCheckResult:
    """Check map quality; returns MapCheckResult with issues list."""
    min_distance = min_distance if min_distance is not None else settings.expect_min_distance
    max_distance = max_distance if max_distance is not None else settings.expect_max_distance
    min_lux = min_luxuries if min_luxuries is not None else settings.expect_min_luxuries
    min_unique_lux = min_unique_luxuries if min_unique_luxuries is not None else settings.expect_min_unique_luxuries
    min_land_pp = min_land_per_player if min_land_per_player is not None else settings.expect_min_land_per_player
    max_land_pp = max_land_per_player if max_land_per_player is not None else settings.expect_max_land_per_player

    luxury_radius = min_distance // 2
    city_states = set(get_city_states())
    marine_civs = set(get_marine_civs())
    luxuries = get_luxuries()

    tile_map_params = file_dict.get("tileMap", {}).get("mapParameters", {})
    world_wrap = tile_map_params.get("worldWrap", False)
    map_width = tile_map_params.get("mapSize", {}).get("width", 0) if world_wrap else 0

    # Проверяем стартовые позиции ТОЛЬКО реальных игроков-людей. Их берём из
    # gameParameters.players (там явный chosenCiv лишь у человеко-слотов) —
    # это независимо от рулсета и не тащит города-государства. Хардкод-список
    # CITY_STATES заточен под RekMOD: для G&K его города-государства (напр.
    # Bratislava) в нём отсутствуют и раньше ошибочно считались игроками,
    # раздувая порог суши (165×N) и попадая в проверку люксов.
    gp_players = (file_dict.get("gameParameters") or {}).get("players") or []
    human_civs = [
        p.get("chosenCiv") for p in gp_players
        if p.get("playerType") == "Human"
        and p.get("chosenCiv")
        and p.get("chosenCiv") not in ("Spectator", "Random")
    ]
    # Слоты «Random» нацию в сейве не пишут — добираем людей из civilizations.
    human_slots = sum(1 for p in gp_players if p.get("playerType") == "Human"
                      and p.get("chosenCiv") != "Spectator")
    if len(human_civs) < human_slots:
        for civ in file_dict.get("civilizations", []):
            name = civ.get("civName")
            if (civ.get("playerType") == "Human" and name
                    and name not in ("Spectator", "Barbarians") and name not in human_civs):
                human_civs.append(name)
    if human_civs:
        game_nations = human_civs
    else:
        # Фолбэк (нет players в сейве): прежнее поведение по хардкод-списку.
        game_nations = [
            civ["civName"] for civ in file_dict.get("civilizations", [])
            if civ["civName"] not in city_states
        ]

    # Find start positions: palace/special building → settler/pioneer unit
    nations: dict[str, dict] = {}
    for civ in file_dict.get("civilizations", []):
        name = civ["civName"]
        if name not in game_nations:
            continue
        for city in civ.get("cities", []):
            buildings = city.get("cityConstructions", {}).get("builtBuildings", [])
            if "Palace" in buildings or "Orszaggyules" in buildings:
                loc = city.get("location", {})
                nations[name] = {"x": loc.get("x", 0), "y": loc.get("y", 0)}
                break

    count_ocean = 0
    count_coast = 0
    count_tiles = 0
    tiles_dict: dict[tuple, dict] = {}
    banned_wonders_found: set[str] = set()

    for tile in file_dict.get("tileMap", {}).get("tileList", []):
        base = tile.get("baseTerrain", "")
        if base == "Ocean":
            count_ocean += 1
        elif base == "Coast":
            count_coast += 1
        count_tiles += 1

        # Природное чудо тайла (для дуэльного бана — проверяется ниже по числу игроков).
        wonder = tile.get("naturalWonder")
        if wonder in _DUEL_BANNED_WONDERS:
            banned_wonders_found.add(wonder)

        pos = tile.get("position", {})
        x, y = pos.get("x", 0), pos.get("y", 0)
        tiles_dict[(x, y)] = tile

        # Settler / Ranchero / Aahkyayhkya Sai in civilian slot
        if "civilianUnit" in tile and tile["civilianUnit"]["name"] in ("Settler", "Ranchero", "Aahkyayhkya Sai"):
            owner = tile["civilianUnit"]["owner"]
            if owner in game_nations and owner not in nations:
                nations[owner] = {"x": x, "y": y}
        # Pioneer in military slot
        elif "militaryUnit" in tile and tile["militaryUnit"]["name"] == "Pioneer":
            owner = tile["militaryUnit"]["owner"]
            if owner in game_nations and owner not in nations:
                nations[owner] = {"x": x, "y": y}

    if not nations:
        return MapCheckResult(ok=False, issues=["Не найдены стартовые позиции наций"], issues_en=["No civilization starting positions found"])

    # Дистанционные проверки требуют минимум двух стартов (иначе min() по пустому
    # набору соседей падал с ValueError и рушил всю задачу запуска). Неполная
    # генерация (<2 позиций) — это провал карты: сообщаем как несоответствие,
    # чтобы был чистый рестарт, а не краш таска.
    if len(nations) < 2:
        return MapCheckResult(
            ok=False,
            issues=[f"Найдено стартовых позиций: {len(nations)} (нужно ≥2)"],
            issues_en=[f"Starting positions found: {len(nations)} (need ≥2)"],
        )

    boundary_tiles = _find_boundary_tiles(tiles_dict, map_width)

    min_distances: list[int] = []
    marine_no_coast: list[str] = []
    bad_lux: list[str] = []
    bad_lux_en: list[str] = []
    near_edge: list[str] = []

    for name, pos in nations.items():
        # Nearest neighbour distance (with wrap)
        nearest = min(
            _hex_distance(pos, other_pos, map_width)
            for other_name, other_pos in nations.items()
            if other_name != name
        )
        min_distances.append(nearest)

        # Marine civ coast check (with wrap)
        if name in marine_civs:
            has_coast = any(
                (_tile_at(nx, ny, tiles_dict, map_width) or {}).get("baseTerrain") == "Coast"
                for nx, ny in _neighbors(pos["x"], pos["y"])
            )
            if not has_coast:
                marine_no_coast.append(name)

        # Luxury radius check (with wrap)
        lux_counts: dict[str, int] = defaultdict(int)
        for (tx, ty), tile in tiles_dict.items():
            resource = tile.get("resource")
            if resource and resource in luxuries:
                if _hex_distance(pos, {"x": tx, "y": ty}, map_width) <= luxury_radius:
                    lux_counts[resource] += 1

        total_lux = sum(lux_counts.values())
        unique_lux = len(lux_counts)
        if total_lux < min_lux or unique_lux < min_unique_lux:
            bad_lux.append(f"{name} (всего={total_lux}, уник={unique_lux})")
            bad_lux_en.append(f"{name} (total={total_lux}, unique={unique_lux})")

        # Edge proximity check: must be >1 tile from real (non-wrapping) boundary
        for (bx, by) in boundary_tiles:
            if _hex_distance(pos, {"x": bx, "y": by}, map_width) <= 1:
                near_edge.append(name)
                break

    water = count_ocean + count_coast
    land = count_tiles - water
    player_count = len(nations)
    expect_min_land = min_land_pp * player_count
    expect_max_land = max_land_pp * player_count
    min_dist = min(min_distances)
    max_dist = max(min_distances)

    issues: list[str] = []
    issues_en: list[str] = []
    if land < expect_min_land:
        issues.append(f"Суша {land} < {expect_min_land} (мин {min_land_pp}/игрок)")
        issues_en.append(f"Land {land} < {expect_min_land} (min {min_land_pp}/player)")
    if land > expect_max_land:
        issues.append(f"Суша {land} > {expect_max_land} (макс {max_land_pp}/игрок)")
        issues_en.append(f"Land {land} > {expect_max_land} (max {max_land_pp}/player)")
    if min_dist < min_distance:
        issues.append(f"Мин. дистанция {min_dist} < {min_distance}")
        issues_en.append(f"Min. distance {min_dist} < {min_distance}")
    if max_dist > max_distance:
        issues.append(f"Макс. дистанция {max_dist} > {max_distance}")
        issues_en.append(f"Max. distance {max_dist} > {max_distance}")
    if marine_no_coast:
        issues.append(f"Морские нации без побережья: {', '.join(marine_no_coast)}")
        issues_en.append(f"Maritime civilizations without coast: {', '.join(marine_no_coast)}")
    if bad_lux:
        issues.append(
            f"Люксы в радиусе {luxury_radius} (нужно ≥{min_lux} всего и ≥{min_unique_lux} уник):\n  "
            + "\n  ".join(bad_lux)
        )
        issues_en.append(
            f"Luxuries within radius {luxury_radius} (need ≥{min_lux} total and ≥{min_unique_lux} unique):\n  "
            + "\n  ".join(bad_lux_en)
        )
    if near_edge:
        issues.append(f"Нации у края карты (≤1 тайла от границы): {', '.join(near_edge)}")
        issues_en.append(f"Civilizations near map edge (≤1 tile from boundary): {', '.join(near_edge)}")
    # Дуэль (ровно 2 игрока): бан сильных природных чудес — если есть, рестартим карту.
    if legacy_duel_wonder_ban and player_count == 2 and banned_wonders_found:
        issues.append(
            "Запрещённые для дуэли природные чудеса на карте: "
            + ", ".join(sorted(banned_wonders_found))
        )

        issues_en.append("Natural wonders banned in duels on the map: " + ", ".join(sorted(banned_wonders_found)))

    avg_dist = sum(min_distances) / len(min_distances)
    median_dist = statistics.median(min_distances)

    details = {
        "thresholds": {
            "land_range": [expect_min_land, expect_max_land],
            "dist_range": [min_distance, max_distance],
            "lux_min": min_lux,
            "lux_unique_min": min_unique_lux,
            "lux_radius": luxury_radius,
        },
        "land": land,
        "water": water,
        "tiles": count_tiles,
        "land_pct": round((land / count_tiles * 100) if count_tiles else 0, 2),
        "players": player_count,
        "duel_banned_wonders": sorted(banned_wonders_found),
        "world_wrap": world_wrap,
        "map_width": map_width,
        "distances": {
            "min": min_dist,
            "max": max_dist,
            "median": float(median_dist),
            "avg": round(avg_dist, 2),
        },
    }

    return MapCheckResult(ok=not issues, issues=issues, details=details, issues_en=issues_en)
