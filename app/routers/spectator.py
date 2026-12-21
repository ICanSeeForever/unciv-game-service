"""Public (unauthenticated) read-only state for the unciv-web spectator viewer.

This router is intentionally mounted WITHOUT the API-key dependency: the web
frontend is public and renders exactly this data, so we expose a denormalized,
read-only projection of the save instead of shipping the game-service API key
to the web tier. Games are addressed by unguessable UUIDs.
"""
from httpx import HTTPStatusError, RequestError
import json
import copy
import hashlib
import asyncio
import time
import os
import re
import tarfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app.config import settings
from app.game.fetcher import get_save_dict, make_single_player
from app.game.parser import decode_save, encode_save, save_identity
from app.game.native_stats import compute_income_native
from app.services.replay_artifacts import staged_artifacts, artifacts, io_lane, native_lane, engine_revision, file_digest, SCHEMA, Busy

router = APIRouter(prefix="/games", tags=["spectator"])

# Second router (different prefix) for the game/turn browser the web viewer uses.
browser = APIRouter(prefix="/spectator", tags=["spectator"])
exports = APIRouter(prefix="/internal/replay-export", tags=["spectator"])

_GAME_ID_RE = re.compile(r"^[0-9a-f-]{32,}$", re.IGNORECASE)
_RESERVED_FOLDERS = {"trash", "rotate"}


class ReplayExportSource(BaseModel):
    name: str | None = None
    game_id: str | None = None
    turn: str = "current"
    snap: int | None = Field(default=None, ge=0)
    rfile: str | None = None
    nations: list[str] = Field(default_factory=list)


async def _replay_export_save(source: ReplayExportSource) -> dict:
    """Read the same source selectors as the viewer, without remapping/mutating it."""
    if bool(source.name) == bool(source.game_id):
        raise HTTPException(status_code=400, detail="Specify name or game_id")
    if source.game_id:
        if not _GAME_ID_RE.fullmatch(source.game_id):
            raise HTTPException(status_code=400, detail="Invalid game_id")
        try:
            return await get_save_dict(source.game_id)
        except FileNotFoundError:
            if not settings.uncivserver_url:
                raise HTTPException(status_code=404, detail="Save unavailable")
            try:
                return await get_save_dict(source.game_id, host=settings.uncivserver_url)
            except FileNotFoundError:
                raise HTTPException(status_code=404, detail="Save unavailable")
    folder = _backup_folder(source.name)
    # Match game_state's precedence, including duplicate turn numbers after restarts.
    if source.rfile:
        return await io_lane.run(_extract_rotate_save, _rotate_folder(source.name), source.rfile)
    if source.turn == "current":
        save, _, _ = await _load_current(folder)
        return save
    if source.snap is not None:
        return await io_lane.run(_extract_backup_save_by_idx, folder, source.snap)
    if not source.turn.isdigit():
        raise HTTPException(status_code=400, detail="Invalid turn")
    return await io_lane.run(_extract_backup_save, folder, int(source.turn))


@exports.post("/{kind}", summary="Replay files for the admin-only core endpoint")
async def replay_export(kind: Literal["save", "single", "civs"], source: ReplayExportSource):
    # This internal router requires the service API key; core enforces the admin role.
    try:
        save = await _replay_export_save(source)
    except HTTPStatusError as exc:
        raise HTTPException(status_code=404 if exc.response.status_code == 404 else 502,
                            detail="Save unavailable")
    except RequestError:
        raise HTTPException(status_code=502, detail="Game host unavailable")
    if kind == "civs":
        return {"civs": [c["civName"] for c in save.get("civilizations", [])
                         if c.get("playerType") == "Human" and c.get("civName")
                         and c["civName"] != "Barbarians"]}
    if kind == "single":
        if not source.nations:
            raise HTTPException(status_code=400, detail="no_nations")
        try:
            save = make_single_player(save, source.nations)
        except ValueError:
            raise HTTPException(status_code=422, detail="Unknown nations")
    gid = str(save.get("gameId") or "")
    return {"save": save, "filename": gid if _GAME_ID_RE.fullmatch(gid) else "replay"}

def _backup_folder(name: str) -> Path:
    """Validated path to a per-game backup folder (guards against traversal)."""
    clean = name.strip("/")
    if not clean or ".." in clean.split("/") or clean in _RESERVED_FOLDERS:
        raise HTTPException(status_code=400, detail="bad game name")
    path = Path(settings.get_backup_path()) / clean
    if not path.is_dir():
        raise HTTPException(status_code=404, detail=f"No backup folder: {name}")
    return path


def _archives(folder: Path) -> list[Path]:
    """The folder's .tar.gz backups, oldest → newest (matches /spectate ordering)."""
    files = [p for p in folder.iterdir() if p.is_file() and p.name.endswith(".tar.gz")]
    files.sort(key=lambda p: p.stat().st_mtime)
    return files


def _turns_of(folder: Path) -> list[int]:
    """Sorted unique turn numbers, parsed from the ``{turn}_...`` filename prefix."""
    turns: set[int] = set()
    for p in _archives(folder):
        head = p.name.split("_", 1)[0]
        if head.isdigit():
            turns.add(int(head))
    return sorted(turns)


def _archive_identity(path: Path) -> str:
    """Digest of compressed archive bytes, NOT canonical decoded snapshotId.

    Metadata must never inflate historical saves. Exact archive copies can be
    deduplicated cheaply; differently packed representations are conservatively
    retained until selected. Scene/full owns the authoritative save identity.
    """
    return "sha256:" + file_digest(path)


def _snapshots_of(folder: Path) -> list[dict]:
    """Every backup snapshot in CHRONOLOGICAL (mtime) order — NOT deduped by turn.

    После рестарта карта пересоздаётся и номера ходов сбрасываются, поэтому один
    и тот же номер может встречаться несколько раз (старая и новая карта). Здесь
    отдаём полную последовательность как она была во времени: каждому снапшоту —
    legacy ``idx`` (изменяемая позиция в mtime-порядке), номер хода, нация и метка."""
    out: list[dict] = []
    for idx, p in enumerate(_archives(folder)):
        parts = p.name[:-len(".tar.gz")].split("_") if p.name.endswith(".tar.gz") \
            else p.name.split("_")
        head = parts[0]
        if not head.isdigit():
            continue
        nation = parts[1] if len(parts) > 1 else ""
        ts = "_".join(parts[2:]) if len(parts) > 2 else ""
        out.append({"idx": idx, "turn": int(head), "nation": nation, "ts": ts, "archiveDigest": _archive_identity(p)})
    return out


def _rotate_folder(name: str) -> Path | None:
    """Папка ротации игры (``{backup_path}/rotate/{name}``) — последние ~30
    пер-ходовых бэкапов. None, если её нет."""
    path = Path(settings.get_backup_path()) / "rotate" / name.strip("/")
    return path if path.is_dir() else None


def _snapshot_key(turn: int, nation: str) -> tuple[int, str]:
    """Ключ совпадения бэкапа и ротации: номер хода + нация (дату не учитываем)."""
    return (turn, nation)


def _merged_snapshots(folder: Path, rot: Path) -> list[dict]:
    """Снапшоты бэкапа + ротации в общей хронологии (mtime). Только одинаковое
    архивное содержимое (байт-в-байт) дедуплицируется; одинаковый ход/нация другой ветки сохраняется. Записи ротации адресуются именем файла
    (``rfile``): ротация крутится, позиционный idx у неё нестабилен."""
    rot_items: list[tuple[float, dict]] = []
    for p in _archives(rot):
        parts = p.name[:-len(".tar.gz")].split("_")
        if not parts[0].isdigit():
            continue
        rot_items.append((p.stat().st_mtime, {
            "turn": int(parts[0]),
            "nation": parts[1] if len(parts) > 1 else "",
            "ts": "_".join(parts[2:]) if len(parts) > 2 else "",
            "src": "rotate",
            "rfile": p.name,
            "archiveDigest": _archive_identity(p),
        }))
    rot_keys = {s["archiveDigest"] for _, s in rot_items}
    archives = _archives(folder)
    main_items: list[tuple[float, dict]] = []
    for s in _snapshots_of(folder):
        if s["archiveDigest"] in rot_keys:
            continue
        main_items.append((archives[s["idx"]].stat().st_mtime, {**s, "src": "backup"}))
    merged = main_items + rot_items
    merged.sort(key=lambda x: x[0])
    return [s for _, s in merged]


def _extract_rotate_save(rot: Path | None, rfile: str) -> dict:
    """Decode a rotation snapshot addressed by its archive filename."""
    if rot is None:
        raise HTTPException(status_code=404, detail="No rotation for this game")
    if "/" in rfile or "\\" in rfile or rfile.startswith(".") \
            or not rfile.endswith(".tar.gz"):
        raise HTTPException(status_code=400, detail="bad rotation file")
    archive = rot / rfile
    if not archive.is_file():
        raise HTTPException(status_code=404, detail=f"No rotation snapshot {rfile}")
    return _decode_archive(archive)


def _decode_archive(archive: Path) -> dict:
    try:
        with tarfile.open(archive, "r:gz") as tar:
            member = _save_member(tar)
            f = tar.extractfile(member) if member else None
            if f is None:
                raise HTTPException(status_code=500, detail="No save inside backup archive")
            return decode_save(f.read().decode("utf-8").strip())
    except (tarfile.TarError, OSError) as e:
        raise HTTPException(status_code=500, detail=f"Bad backup archive: {e}")


def _extract_backup_save_by_idx(folder: Path, idx: int) -> dict:
    """Decode the save for a snapshot addressed by its chronological ``idx``."""
    archives = _archives(folder)
    if idx < 0 or idx >= len(archives):
        raise HTTPException(status_code=404, detail=f"No snapshot #{idx}")
    return _decode_archive(archives[idx])


def _save_member(tar: tarfile.TarFile):
    """The main save entry inside a backup archive (UUID-named, not the preview)."""
    for member in tar.getmembers():
        base = os.path.basename(member.name)
        if "-" in base and "Preview" not in base:
            return member
    return None


def _resolve_uuid(folder: Path) -> str | None:
    """The game's live UUID, read from the save entry name inside its first backup."""
    for archive in _archives(folder):
        try:
            # Legacy metadata fallback needs only the entry name, not a scan of
            # all gzip contents via getmembers(). Stop at the first save header.
            with tarfile.open(archive, "r|gz") as tar:
                for member in tar:
                    base = os.path.basename(member.name)
                    if "-" in base and "Preview" not in base:
                        return base
        except (tarfile.TarError, OSError):
            continue
    return None


def _extract_backup_save(folder: Path, turn: int) -> dict:
    """Decode the save for a given turn straight from its backup archive (no disk write)."""
    archive = next((p for p in _archives(folder) if p.name.split("_", 1)[0] == str(turn)), None)
    if archive is None:
        raise HTTPException(status_code=404, detail=f"No backup for turn {turn}")
    return _decode_archive(archive)


def _has_live_save(uuid: str | None) -> bool:
    """Whether a live (in-data) save exists in MultiplayerFiles for this UUID."""
    if not uuid:
        return False
    return (Path(settings.civ_path) / "MultiplayerFiles" / uuid).is_file()


def _current_source(folder: Path) -> tuple[str | None, str | None]:
    """Session UUID/host; synced games prefer local, archives are legacy fallback.

    An external-only game's stale local copy must never override its HOST.
    """
    try:
        params = json.loads((_CORE_SESSIONS_PATH.parent / folder.name /
                             "game_params.json").read_text("utf-8"))
    except (OSError, ValueError):
        params = {}
    uuid = str(params.get("GAME_ID") or "").strip()
    if not _GAME_ID_RE.fullmatch(uuid):
        uuid = _resolve_uuid(folder)
    host = str(params.get("HOST") or "").strip().rstrip("/")
    if host == "https://unciv.icanseeforever.com":
        host = ""
    if params.get("SYNC"):
        if _has_live_save(uuid):
            return uuid, None
        host = host or "https://uncivserver.xyz"
    return uuid, host or None


async def _load_current(folder: Path) -> tuple[dict, str, Path | None]:
    if _session_statuses().get(folder.name) in _ENDED_STATUSES:
        paths = await io_lane.run(_archives, folder)
        if not paths:
            raise HTTPException(status_code=404, detail="No archived snapshot")
        save = await io_lane.run(_decode_archive, paths[-1])
        return save, str(save.get("gameId") or folder.name), paths[-1]
    uuid, host = await io_lane.run(_current_source, folder)
    if not uuid:
        raise HTTPException(status_code=404, detail="No live save for this game")
    try:
        save = await get_save_dict(uuid, host=host)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="No live save for this game")
    except HTTPStatusError as exc:
        status = 404 if exc.response.status_code == 404 else 502
        raise HTTPException(status_code=status, detail="External live save unavailable")
    except RequestError:
        raise HTTPException(status_code=502, detail="External game host unavailable")
    path = None if host else Path(settings.civ_path) / "MultiplayerFiles" / uuid
    return save, uuid, path


def _tile_owner_by_position(save: dict) -> dict[tuple, str]:
    """Map (x, y) -> owning civ name, derived from each city's owned tiles."""
    owners: dict[tuple, str] = {}
    for civ in save.get("civilizations") or []:
        civ_name = civ.get("civName")
        for city in civ.get("cities") or []:
            for pos in city.get("tiles") or []:
                if isinstance(pos, dict):
                    # libGDX Json omits a Vector2 component when it's 0, so a
                    # missing x/y means 0 — must match the tileList default below,
                    # otherwise every owned tile on the x=0 / y=0 axes is lost.
                    owners[(pos.get("x", 0), pos.get("y", 0))] = civ_name
    return owners


def _worked_positions(save: dict) -> set[tuple]:
    """Set of (x, y) tiles currently worked by a citizen of some city."""
    worked: set[tuple] = set()
    for civ in save.get("civilizations") or []:
        for city in civ.get("cities") or []:
            for pos in city.get("workedTiles") or []:
                if isinstance(pos, dict):
                    worked.add((pos.get("x", 0), pos.get("y", 0)))
    return worked


def _unit_trail(unit: dict, cur_x: int, cur_y: int) -> list[dict]:
    """Unit's recorded movement (Unciv movementMemories) as {x, y, type} points.

    Mirrors Unciv updateMovementOverlay: an arrow is drawn to each point using
    THAT point's move type (libGDX omits the default type "UnitMoved"), between
    consecutive memories and finally from the last memory to the unit's current
    tile using mostRecentMoveType. The arrow art encodes the type/colour
    (UnitMoved=blue, UnitAttacked=red, UnitTeleported/UnitWithdrew=white).
    Consecutive duplicate positions collapse so idle units draw nothing.
    """
    points: list[dict] = []

    def push(x, y, mtype):
        pt = {"x": x, "y": y, "type": mtype or "UnitMoved"}
        if not points or (points[-1]["x"], points[-1]["y"]) != (x, y):
            points.append(pt)
        else:
            points[-1]["type"] = pt["type"]  # keep the later type on a repeat

    for mem in unit.get("movementMemories") or []:
        pos = (mem or {}).get("position") or {}
        push(pos.get("x", 0), pos.get("y", 0), (mem or {}).get("type"))
    push(cur_x, cur_y, unit.get("mostRecentMoveType"))
    return points


def _unit_record(unit: dict, x: int, y: int, *, military: bool, air: bool,
                 building: str | None = None) -> dict:
    """Normalize one unit for the viewer (position, move arrow, attack targets)."""
    health = unit.get("health")
    # A pending multi-turn move is stored as action "moveTo <x>,<y>" — Unciv draws
    # a white "UnitMoving" arrow to that destination (isMoving()).
    move_to = None
    action = str(unit.get("action") or "")
    if action.startswith("moveTo "):
        try:
            mx, my = action.split(" ", 1)[1].split(",")
            move_to = {"x": int(mx), "y": int(my)}
        except (ValueError, IndexError):
            move_to = None
    # Tiles this unit attacked this turn (attacksSinceTurnStart) → red attack arrows.
    attacks = [
        {"x": a.get("x", 0), "y": a.get("y", 0)}
        for a in (unit.get("attacksSinceTurnStart") or [])
        if isinstance(a, dict)
    ]
    # Promotions drive the unit's exact sight range in vision mode (Scouting,
    # Sentry, Extra Sight, …) on top of the base unit's own Sight uniques.
    promotions = list(((unit.get("promotions") or {}).get("promotions")) or [])
    return {
        "x": x,
        "y": y,
        "name": unit.get("name") or "",
        "owner": unit.get("owner") or unit.get("originalOwner"),
        "military": military,
        "air": air,
        "health": int(health) if health is not None else 100,
        "trail": _unit_trail(unit, x, y),
        "moveTo": move_to,
        "attacks": attacks,
        "promotions": promotions,
        # Status shown in the viewer: fortified (flag → shield), sleeping (sleep
        # sub-badge), or the improvement a worker is building (shown in a sub-badge).
        "fortified": action.startswith("Fortify"),
        "sleeping": action.startswith("Sleep"),
        "building": building,
    }


def _extract_units(save: dict) -> list[dict]:
    """Units on the map, from each tile's civilian/military/air unit slots."""
    units: list[dict] = []
    for tile in (save.get("tileMap") or {}).get("tileList") or []:
        if not isinstance(tile, dict):
            continue
        pos = tile.get("position") or {}
        x, y = pos.get("x", 0), pos.get("y", 0)
        # Improvement being built on this tile (worker action) — attach to the
        # civilian unit standing on it, which is the one doing the building.
        q = tile.get("improvementQueue") or []
        building = q[0].get("improvement") if q and isinstance(q[0], dict) else None
        for key in ("civilianUnit", "militaryUnit"):
            unit = tile.get(key)
            if isinstance(unit, dict):
                units.append(_unit_record(
                    unit, x, y, military=key == "militaryUnit", air=False,
                    building=building if key == "civilianUnit" else None))
        # Air units are a LIST on the tile (a city can hold several).
        for unit in tile.get("airUnits") or []:
            if isinstance(unit, dict):
                units.append(_unit_record(unit, x, y, military=True, air=True))
    return units


def _civ_attacks(save: dict) -> list[dict]:
    """Civ-level attack memories (source -> target) for red attack arrows."""
    out: list[dict] = []
    for civ in save.get("civilizations") or []:
        for a in civ.get("attacksSinceTurnStart") or []:
            src = (a or {}).get("source") or {}
            tgt = (a or {}).get("target") or {}
            out.append({
                "fromX": src.get("x", 0), "fromY": src.get("y", 0),
                "toX": tgt.get("x", 0), "toY": tgt.get("y", 0),
            })
    return out


def _major_civ_names(save: dict) -> set[str] | None:
    """Names of the playable MAJOR civs = the nations chosen by players
    (``gameParameters.players[].chosenCiv``), minus the Spectator pseudo-civ.

    Ruleset-agnostic and reliable for both G&K and RekMOD saves — city-states are
    added by the engine and never appear in ``players``. Returns None if the save
    carries no usable player roster (then callers fall back to keeping everyone)."""
    players = (save.get("gameParameters") or {}).get("players") or []
    majors = {
        p.get("chosenCiv") for p in players
        if isinstance(p, dict) and p.get("chosenCiv")
        and p.get("chosenCiv") not in ("Spectator", "Random")
    }
    # Слот с «Random» (в сейве chosenCiv тогда опущен) не называет нацию — её
    # знают только сами civilizations: человек (playerType Human) или мажор
    # с историей статистики (statsHistory пишется только мажорам).
    slots = sum(1 for p in players
                if isinstance(p, dict) and p.get("chosenCiv") != "Spectator")
    if len(majors) < slots:
        for civ in save.get("civilizations") or []:
            name = civ.get("civName")
            if not name or name in ("Spectator", "Barbarians"):
                continue
            if civ.get("playerType") == "Human" or civ.get("statsHistory"):
                majors.add(name)
    return majors or None


def _player_civs(save: dict) -> list[str]:
    """Playable major civs present on the map (own a city or a unit), for the
    vision-mode picker. Excludes Spectator, Barbarians and all city-states.

    City-states are dropped on the backend via the player roster (chosenCiv) so this
    works identically for G&K and RekMOD without relying on the frontend's bundled
    (RekMOD) nation metadata. Falls back to keeping every non-barbarian civ only when
    the save has no player roster.
    """
    unit_owners: set[str] = set()
    for tile in (save.get("tileMap") or {}).get("tileList") or []:
        if not isinstance(tile, dict):
            continue
        for key in ("civilianUnit", "militaryUnit"):
            u = tile.get(key)
            if isinstance(u, dict) and u.get("owner"):
                unit_owners.add(u["owner"])
        for u in tile.get("airUnits") or []:
            if isinstance(u, dict) and u.get("owner"):
                unit_owners.add(u["owner"])
    majors = _major_civ_names(save)
    out: list[str] = []
    for civ in save.get("civilizations") or []:
        name = civ.get("civName")
        if not name or name in ("Spectator", "Barbarians"):
            continue
        if majors is not None and name not in majors:
            continue  # city-state (or non-roster civ) — not a playable nation
        if (civ.get("cities") or []) or name in unit_owners:
            out.append(name)
    return out


# core-service user cards (playerId -> telegram nick), mounted read-only. Cached by
# file mtime so nick changes are picked up without a restart.
_CORE_CARDS_PATH = Path("/data/core/global_params.json")
_cards_cache: dict = {"mtime": -1.0, "map": {}}


def _player_id_to_name() -> dict[str, str]:
    """{playerId: telegram nick} from core-service's USER_CARDS, or {} if unavailable."""
    try:
        mtime = _CORE_CARDS_PATH.stat().st_mtime
    except OSError:
        return {}
    if mtime != _cards_cache["mtime"]:
        out: dict[str, str] = {}
        try:
            data = json.loads(_CORE_CARDS_PATH.read_text("utf-8"))
            for card in (data.get("USER_CARDS") or []):
                uid = str(card.get("id") or "")
                tr = card.get("transports") or {}
                name = tr.get("telegram") or next((n for n in tr.values() if n), None)
                if uid and name:
                    out[uid] = str(name)
        except Exception:
            out = {}
        _cards_cache["mtime"] = mtime
        _cards_cache["map"] = out
    return _cards_cache["map"]


# core-service session index (game name -> status), mounted read-only. Used to keep
# unfinished games out of the spectator: watching a live game would leak fog-of-war
# to its own players. Cached by file mtime.
_CORE_SESSIONS_PATH = Path("/data/core/sessions_index.json")
_sessions_cache: dict = {"mtime": -1.0, "map": {}}
_ENDED_STATUSES = {"ended", "finished"}


def _session_statuses() -> dict[str, str]:
    """{game name: status} from core-service's session index, or {} if unavailable."""
    try:
        mtime = _CORE_SESSIONS_PATH.stat().st_mtime
    except OSError:
        return {}
    if mtime != _sessions_cache["mtime"]:
        out: dict[str, str] = {}
        try:
            data = json.loads(_CORE_SESSIONS_PATH.read_text("utf-8"))
            for name, info in (data or {}).items():
                st = (info or {}).get("status")
                if st is not None:
                    out[str(name)] = str(st).strip().lower()
        except Exception:
            out = {}
        _sessions_cache["mtime"] = mtime
        _sessions_cache["map"] = out
    return _sessions_cache["map"]


def _is_spectatable(name: str) -> bool:
    """A game may be spectated only when it is finished. Games with a known, non-ended
    status (active/draft) are hidden; folders with no index entry are treated as legacy
    archives and kept."""
    st = _session_statuses().get(name)
    return st is None or st in _ENDED_STATUSES


# UUIDs of games that are NOT finished, so the by-UUID live-save endpoint can reject
# them too (the by-name endpoints already do). Only non-ended games are resolved (a
# tiny set), and the result is cached by the session-index mtime.
_blocked_uuids_cache: dict = {"mtime": -1.0, "set": set()}


def _blocked_uuids() -> set[str]:
    try:
        mtime = _CORE_SESSIONS_PATH.stat().st_mtime
    except OSError:
        return set()
    if mtime != _blocked_uuids_cache["mtime"]:
        blocked: set[str] = set()
        for name, st in _session_statuses().items():
            if st in _ENDED_STATUSES:
                continue
            try:
                uuid = _resolve_uuid(_backup_folder(name))
            except HTTPException:
                uuid = None
            if uuid:
                blocked.add(uuid)
        _blocked_uuids_cache["mtime"] = mtime
        _blocked_uuids_cache["set"] = blocked
    return _blocked_uuids_cache["set"]


def _unbox_num(v) -> float:
    """Old libGDX JSON boxes numbers as {"class": ..., "value": N}; new saves store a
    plain int. Return the numeric value from either form (0 if not numeric)."""
    if isinstance(v, dict):
        v = v.get("value", 0)
    return v if isinstance(v, (int, float)) else 0


# Java primitive/boxed types libGDX writes as {"class": <type>, "value": X} in older
# saves (when a collection's element type is ambiguous). We normalise these to plain X.
_JAVA_BOX_TYPES = frozenset({
    "java.lang.Integer", "java.lang.Long", "java.lang.Short", "java.lang.Byte",
    "java.lang.Float", "java.lang.Double", "java.lang.Boolean", "java.lang.String",
    "int", "long", "short", "byte", "float", "double", "boolean",
})


def _unbox_save(o) -> None:
    """Recursively replace boxed primitives {"class": <java-type>, "value": X} with X,
    in place, so the pure-Python denormalizers (which expect plain ints) handle old
    saves. The native engine still gets the original (boxed) save — it reads its own
    format and migrates it itself."""
    if isinstance(o, dict):
        for k, v in o.items():
            if (isinstance(v, dict) and len(v) == 2
                    and v.get("class") in _JAVA_BOX_TYPES and "value" in v):
                o[k] = v["value"]
            else:
                _unbox_save(v)
    elif isinstance(o, list):
        for i, v in enumerate(o):
            if (isinstance(v, dict) and len(v) == 2
                    and v.get("class") in _JAVA_BOX_TYPES and "value" in v):
                o[i] = v["value"]
            else:
                _unbox_save(v)


def _city_positions(positions) -> list[dict]:
    return [{"x": p.get("x", 0), "y": p.get("y", 0)}
            for p in (positions or []) if isinstance(p, dict)]


def _city_queue(cc: dict) -> list[dict]:
    names = list(cc.get("constructionQueue") or [])
    # Old saves may serialize the active construction separately.
    current = cc.get("currentConstructionFromQueue")
    if current and (not names or names[0] != current):
        names.insert(0, current)
    progress = cc.get("inProgressConstructions") or {}
    seen = set()
    result = []
    for name in names:
        result.append({"name": name,
                       "workDone": 0 if name in seen else _unbox_num(progress.get(name, 0)),
                       "cost": None, "turns": None, "isPerpetual": None})
        seen.add(name)
    return result


def _extract_cities(save: dict) -> list[dict]:
    """Cities with the data the web viewer's city button plate needs (Unciv CityButton)."""
    cities: list[dict] = []
    for civ in save.get("civilizations") or []:
        owner = civ.get("civName")
        owner_techs = len(((civ.get("tech") or {}).get("techsResearched")) or [])
        for city in civ.get("cities") or []:
            loc = city.get("location") or {}
            cc = city.get("cityConstructions") or {}
            built = cc.get("builtBuildings") or []
            queue = _city_queue(cc)
            pop = city.get("population") or {}
            # Capital = holds a building that "Indicates the capital city"
            # (Palace, or Hungary's Orszaggyules) — NOT isOriginalCapital, which
            # stays true for former capitals that were moved/conquered.
            is_capital = "Palace" in built or "Orszaggyules" in built
            cities.append({
                "id": city.get("id") or None,
                "x": loc.get("x", 0),
                "y": loc.get("y", 0),
                "name": city.get("name") or "",
                "owner": owner,
                "isCapital": is_capital,
                # libGDX omits population when it's the class default (1), so a
                # missing value means a size-1 city, not size 0.
                "population": pop.get("population", 1),
                "foodStored": pop.get("foodStored", 0),
                "construction": dict(queue[0]) if queue else None,
                "productionQueue": queue,
                "productionCatalog": None,
                "specialistDetails": None,
                "greatPeople": None,
                # Only the native follower allocation can determine majority religion.
                # Largest raw pressure may have no majority (or represent atheism).
                "religion": None,
                "borderExpansion": None,
                "religionDetails": None,
                "health": city.get("health", 0),
                "buildings": list(built),
                "buildingDetails": [
                    {"name": name, "isWonder": None, "isNationalWonder": None,
                     "isCapital": True if name in ("Palace", "Orszaggyules") else None}
                    for name in built
                ],
                "ownedTiles": _city_positions(city.get("tiles")),
                "lockedTiles": _city_positions(city.get("lockedTiles")),
                "ownerTechs": owner_techs,
                # For the per-turn city stats (production/food -> construction &
                # growth turns, starvation): tiles this city works + its specialists.
                "workedTiles": [
                    {"x": p.get("x", 0), "y": p.get("y", 0)}
                    for p in (city.get("workedTiles") or [])
                    if isinstance(p, dict)
                ],
                "specialists": {k: int(v) for k, v in (pop.get("specialistAllocations") or {}).items()},
                # Puppeted cities don't benefit from social policies (stats engine).
                # Плюс иконка-сателлит под плашкой (Unciv OtherIcons/Puppet).
                "isPuppet": bool(city.get("isPuppet")),
                # Город в процессе сжигания (Unciv CityInfo.isBeingRazed) — иконка
                # огня под плашкой, как в StatusTable оригинала (OtherIcons/Fire).
                "isBeingRazed": bool(city.get("isBeingRazed")),
                # Бунт (Unciv City.isInResistance = флаг Resistance в flagsCountdown)
                # — иконка StatIcons/Resistance под плашкой.
                "isInResistance": "Resistance" in (city.get("flagsCountdown") or {}),
            })
    return cities


def _religions(save: dict) -> list[dict]:
    """Founded religions + pantheons for the viewer's religion overview (Unciv
    ReligionOverviewTab). The frontend filters founded ones and computes follower
    counts from cities; belief effects come from the mod's Beliefs.json."""
    holy: dict[str, str] = {}
    for civ in save.get("civilizations") or []:
        for city in civ.get("cities") or []:
            rc = city.get("religion") or {}
            name = rc.get("religionThisIsTheHolyCityOf")
            if name:
                holy[name] = city.get("name")
    out: list[dict] = []
    for key, r in (save.get("religions") or {}).items():
        name = r.get("name") or key
        out.append({
            "name": name,
            "displayName": r.get("displayName") or name,
            "founder": r.get("foundingCivName"),
            "holyCity": holy.get(name),
            "founderBeliefs": list(r.get("founderBeliefs") or []),
            "followerBeliefs": list(r.get("followerBeliefs") or []),
        })
    return out


def _civ_economy(save: dict) -> dict:
    """Per-civ economy shown in the viewer's top resource bar (Unciv EmpireOverview
    / the world-screen top stats). Only the save-backed scalars are extracted here;
    per-turn income (gold/science/culture/faith, net happiness) is computed on the
    frontend stats engine, and the tech/policy/religion lists drive the click-through
    windows. Keyed by civName; the frontend shows the entry for the selected nation
    (and all-zero for the spectator, i.e. no nation selected)."""
    out: dict[str, dict] = {}
    for civ in save.get("civilizations") or []:
        name = civ.get("civName")
        if not name or name in ("Spectator", "Barbarians"):
            continue
        tech = civ.get("tech") or {}
        policies = civ.get("policies") or {}
        religion = civ.get("religionManager") or {}
        golden = civ.get("goldenAges") or {}
        out[name] = {
            # Exact, straight from the save.
            "gold": int(civ.get("gold") or 0),
            "storedCulture": int(policies.get("storedCulture") or 0),
            "storedFaith": int(religion.get("storedFaith") or 0),
            "storedHappiness": int(golden.get("storedHappiness") or 0),
            "numberOfGoldenAges": int(golden.get("numberOfGoldenAges") or 0),
            "techsResearched": list(tech.get("techsResearched") or []),
            # {techName: accumulatedScience} for the tech currently being researched.
            "techsInProgress": dict(tech.get("techsInProgress") or {}),
            "currentTech": (tech.get("techsToResearch") or [None])[0],
            # Recent science per turn (Unciv keeps the last 8) — a good proxy for
            # the "+science" figure until the full stats engine lands.
            "scienceOfLast8Turns": list(tech.get("scienceOfLast8Turns") or []),
            "adoptedPolicies": list(policies.get("adoptedPolicies") or []),
            "numberOfAdoptedPolicies": int(policies.get("numberOfAdoptedPolicies") or 0),
            "religionState": religion.get("religionState"),
        }
    return out


@router.get(
    "/{game_id}/spectator-state",
    summary="Normalized spectator state for the web viewer (tiles + hex coords + mods)",
    description=(
        "Read-only, denormalized view of the save tailored for unciv-web rendering: "
        "every tile with its Unciv hex coordinates and render-relevant fields, plus "
        "the base ruleset and mod list so the frontend can load the matching assets."
    ),
)
async def spectator_state(game_id: str, request: Request, response: Response):
    if not _GAME_ID_RE.match(game_id):
        raise HTTPException(status_code=400, detail="Invalid game_id format")
    if game_id in await io_lane.run(_blocked_uuids):
        raise HTTPException(status_code=403, detail="Game is not finished")
    try:
        save = await get_save_dict(game_id)
    except FileNotFoundError as e:
        # Локально нет — пробуем внешний Unciv-сервер (uncivserver.xyz). GET идёт
        # через egress-прокси (обход Cloudflare-WAF). Для админского открытия
        # произвольного id в реплее: сначала MultiplayerFiles, затем uncivserver.
        if not settings.uncivserver_url:
            raise HTTPException(status_code=404, detail=str(e))
        try:
            save = await get_save_dict(game_id, host=settings.uncivserver_url)
        except Exception as ext:  # noqa: BLE001
            raise HTTPException(
                status_code=404,
                detail=f"Сейв не найден ни локально, ни на uncivserver: {ext}")
    # playerId отдаём ТОЛЬКО по доверенному внутреннему заголовку от core (тот
    # резолвит по нему сайт-ник и вырезает playerId). Публично userid не палим.
    expose = request.headers.get("X-Resolve-Nicks") == "1"
    response.headers["Cache-Control"] = "private, no-store"
    try:
        state = await _artifact_state(save, game_id, expose=expose)
        payload = await io_lane.run(json.dumps, state, ensure_ascii=False, separators=(",", ":"))
        return Response(payload, media_type="application/json",
                        headers={"Cache-Control": "private, no-store"})
    except (Busy, asyncio.TimeoutError):
        raise HTTPException(status_code=503, detail="Replay preparation busy")


def _civ_player_ids_from_backup(folder: Path) -> dict:
    """{civName: playerId} из последнего бэкапа с непустыми playerId — фолбэк для
    живого сейва, где playerId текущего игрока может отсутствовать."""
    for t in reversed(_turns_of(folder)):
        try:
            bk = _extract_backup_save(folder, t)
        except Exception:  # noqa: BLE001
            continue
        m = {c.get("civName"): str(c.get("playerId") or "")
             for c in bk.get("civilizations") or []
             if c.get("civName") and c.get("playerId")}
        if m:
            return m
    return {}


_BARBARIANS = "Barbarians"


def _diplomacy(save: dict) -> dict:
    """{civName: [враги]} — с кем каждая цивилизация в состоянии войны
    (Unciv DiplomacyManager.diplomaticStatus == 'War'), симметрично. Варвары воюют
    со всеми (Unciv: barbarians at war with everyone). Для красной ауры войны во
    вьюере в режиме обзора (isAtWarWith(viewingCiv))."""
    civs = save.get("civilizations") or []
    names = [c.get("civName") for c in civs if c.get("civName")]
    war: dict[str, set] = {n: set() for n in names}
    for c in civs:
        n = c.get("civName")
        for other, dm in (c.get("diplomacy") or {}).items():
            if not isinstance(dm, dict):
                continue
            # Unciv: DiplomaticStatus по умолчанию = War, поэтому у воюющих ключ
            # diplomaticStatus ОПУСКАЕТСЯ (Peace/Protector пишутся явно). Значит
            # отсутствие статуса у существующей записи = война.
            status = dm.get("diplomaticStatus")
            if status is None or status == "War":
                war.setdefault(n, set()).add(other)
                war.setdefault(other, set()).add(n)
    # Варвары — в состоянии войны со всеми (и наоборот).
    for n in names:
        if n != _BARBARIANS:
            war.setdefault(n, set()).add(_BARBARIANS)
            war.setdefault(_BARBARIANS, set()).add(n)
    return {n: sorted(s) for n, s in war.items()}


def _trade_sides(trade: dict, cities: dict) -> dict:
    sides = {}
    for side in ("ourOffers", "theirOffers"):
        sides[side] = [
            {"name": (cities.get(offer.get("name"), "Non-existent city")
                      if offer.get("type") == "City" else offer.get("name", "")),
             "type": offer.get("type", "Gold"),
             "amount": offer.get("amount", 1), "duration": offer.get("duration", -1)}
            for offer in trade.get(side) or []
        ]
    return sides


def _active_trades(save: dict) -> dict:
    """Accepted diplomacy trades, from each nation's own perspective, never requests."""
    cities = {city.get("id"): city.get("name", "")
              for civ in save.get("civilizations") or [] for city in civ.get("cities") or []}
    out = {}
    for civ in save.get("civilizations") or []:
        name = civ.get("civName")
        if not name or name in {"Spectator", _BARBARIANS}:
            continue
        trades = []
        for other, dm in (civ.get("diplomacy") or {}).items():
            if not isinstance(dm, dict):
                continue
            for trade in dm.get("trades") or []:
                sides = _trade_sides(trade, cities)
                # Immediate offers belong to the accepted bargain too. Keep them
                # alongside ongoing terms, but don't resurrect fully expired trades.
                if any(o["duration"] > 0 for offers in sides.values() for o in offers):
                    trades.append({"otherCiv": other, **sides})
        trades.sort(key=lambda t: max((o["duration"] for o in t["ourOffers"]), default=0))
        out[name] = trades
    return out


def _pending_trades(save: dict) -> dict:
    """Outgoing proposals awaiting acceptance, as in Unciv TradesOverviewTab.

    Requests live on the recipient and their trade is recipient-relative.
    """
    civs = save.get("civilizations") or []
    names = {c.get("civName") for c in civs} - {None, "Spectator", _BARBARIANS}
    aliases = {c.get("civID", c.get("civName")): c.get("civName") for c in civs}
    cities = {city.get("id"): city.get("name", "") for c in civs for city in c.get("cities") or []}
    out = {name: [] for name in names}
    for recipient in civs:
        other = recipient.get("civName")
        if other not in names:
            continue
        for request in recipient.get("tradeRequests") or []:
            sender = aliases.get(request.get("requestingCiv"), request.get("requestingCiv"))
            if sender not in out:
                continue
            sides = _trade_sides(request.get("trade") or {}, cities)
            out[sender].append({"otherCiv": other,
                                "ourOffers": sides["theirOffers"],
                                "theirOffers": sides["ourOffers"]})
    return out


def _notifications(save: dict) -> dict:
    """Only the selected snapshot's saved journal; never reconstruct from future saves."""
    def items(raw):
        result = []
        for n in raw or []:
            if not isinstance(n, dict):
                continue
            locations = []
            for action in n.get("actions") or []:
                for kind, field in (("LocationAction", "location"), ("CityAction", "city")):
                    point = (action.get(kind) or {}).get(field)
                    if isinstance(point, dict) and all(isinstance(point.get(k), (int, float)) for k in ("x", "y")):
                        point = {"x": point["x"], "y": point["y"]}
                        if point not in locations:
                            locations.append(point)
            result.append({"text": n.get("text", ""), "category": n.get("category", "General"),
                           "icons": n.get("icons") or [], "locations": locations})
        return result
    out = {}
    for civ in save.get("civilizations") or []:
        name = civ.get("civName")
        if not name or name in {"Spectator", _BARBARIANS}:
            continue
        current = items(civ.get("notifications"))
        out[name] = {"current": current,
                     "atStart": civ.get("notificationCountAtStartTurn", len(current)),
                     "history": sorted([
                         {"turn": log.get("turn", 0), "notifications": items(log.get("notifications"))}
                         for log in civ.get("notificationsLog") or []
                     ], key=lambda log: log["turn"], reverse=True)}
    return out


def _politics(save: dict) -> dict:
    """Дип-отношения каждой цивы для окна «Политика» (порт Unciv
    GlobalPoliticsOverviewTable.getPoliticsOfCivTable): войны, объявления дружбы,
    осуждения, оборонительные пакты (со счётчиком оставшихся ходов) и союзные
    город-государства. Отношения показываем ТОЛЬКО с ЖИВЫМИ цивами (как getKnownCivs,
    который исключает уничтоженных — у кого не осталось городов).

    Флаги из ``DiplomacyManager.flagsCountdown``: ``DeclarationOfFriendship`` /
    ``Denunciation`` / ``DefensivePact`` — значение = оставшиеся ходы. Война: у Unciv
    ``diplomaticStatus`` по умолчанию War, поэтому у воюющих ключ опущен → отсутствие
    статуса = война."""
    civs = save.get("civilizations") or []
    skip = {"Spectator", _BARBARIANS}
    # Живые — владеют хотя бы одним городом (уничтоженные исключаем).
    alive = {c.get("civName") for c in civs
             if c.get("civName") and (c.get("cities") or [])}

    out: dict[str, dict] = {}
    for c in civs:
        name = c.get("civName")
        if not name or name in skip:
            continue
        wars: list[str] = []
        friends: list[dict] = []
        denounced: list[dict] = []
        pacts: list[dict] = []
        for other, dm in (c.get("diplomacy") or {}).items():
            if other in skip or other == name or other not in alive \
                    or not isinstance(dm, dict):
                continue
            status = dm.get("diplomaticStatus")
            flags = dm.get("flagsCountdown") or {}
            if status is None or status == "War":
                wars.append(other)
            if "DeclarationOfFriendship" in flags:
                friends.append({"civ": other,
                                "turns": int(flags["DeclarationOfFriendship"])})
            if "Denunciation" in flags:
                denounced.append({"civ": other,
                                  "turns": int(flags["Denunciation"])})
            if "DefensivePact" in flags:
                pacts.append({"civ": other,
                              "turns": int(flags["DefensivePact"])})
        out[name] = {"wars": sorted(wars), "friends": friends,
                     "denounced": denounced, "pacts": pacts, "allies": []}
    # Союзные город-государства: у CS поле ``allyCivName`` = мажор-союзник (это и
    # есть авторитетный источник, порог influence считать не нужно).
    for c in civs:
        name = c.get("civName")
        ally = c.get("allyCivName")
        if ally and name in alive and ally in out:
            out[ally]["allies"].append(name)
    return out


def _engine_iron_speeds() -> tuple:
    """Валидные скорости из RekMOD Speeds.json движка + последняя Multiplayer-iron.

    Возвращает (set валидных имён, имя последней Multiplayer-iron по версии).
    Файл — нестрогий Unciv-JSON (комменты/висячие запятые), парсим регуляркой."""
    try:
        from app.game import native_stats as _ns
        live = _ns._live_mod_dir("RekMOD iron")
        installed = _ns._ENGINE_DIR / "mods" / "RekMOD iron"
        mod = live or (installed if installed.exists() else _ns._SRC_DIR / "mods" / "RekMOD iron")
        p = mod / "jsons" / "Speeds.json"
        names = re.findall(r'"name"\s*:\s*"([^"]+)"',
                           p.read_text(encoding="utf-8-sig"))
    except Exception:
        return (frozenset(), None)
    irons = [n for n in names if n.startswith("Multiplayer-iron")]
    latest = max(irons, key=lambda n: [int(x) for x in re.findall(r"\d+", n)] or [0]) \
        if irons else None
    return (frozenset(names), latest)


def _remap_speed_for_engine(save: dict) -> None:
    """Если скорость сейва выпилена из текущего RekMOD (старые игры), подменяем её
    на ближайшую валидную ПЕРЕД подачей в нативный движок — иначе NPE в
    setGlobalTransients (ruleset.speeds[speed]!!) и стата/защита пропадают.
    Для 'Multiplayer-iron-4.5.2fix' берём точное 'Multiplayer-iron-4.5.2', иначе —
    последнюю доступную Multiplayer-iron. На отдаваемые клиенту поля не влияет."""
    gp = save.get("gameParameters")
    if not isinstance(gp, dict):
        return
    # Classic and builtins inherit standard speeds; never map them to iron.
    if gp.get("baseRuleset") != "RekMOD iron" and "RekMOD iron" not in (gp.get("mods") or []):
        return
    speed = gp.get("speed")
    if not speed:
        return
    valid, latest = _engine_iron_speeds()
    if not valid or speed in valid:
        return
    repl = None
    if speed.startswith("Multiplayer-iron"):
        stripped = re.sub(r"[^0-9.]+$", "", speed)  # "…-4.5.2fix" -> "…-4.5.2"
        repl = stripped if stripped in valid else latest
    if repl is None:
        repl = latest or ("Solo-iron" if "Solo-iron" in valid else None)
    if repl:
        gp["speed"] = repl


# statsHistory encodes each turn's ranking snapshot as a run of <char><signed-int>
# pairs; the char is RankingType.idForSerialization (Unciv RankingType.kt). Vanilla set
# only — 'E' (TilesExplored) and any other non-vanilla chars are ignored.
_DEMO_CHARS = {
    "S": "Score", "N": "Population", "C": "Growth", "P": "Production",
    "G": "Gold", "T": "Territory", "F": "Force", "H": "Happiness",
    "W": "Technologies", "A": "Culture",
}
_DEMO_RE = re.compile(r"([A-Za-z])(-?\d+)")


def _decode_demographics(snap: str) -> dict[str, int]:
    """Decode a CivRankingHistory snapshot (e.g. ``S222N7C14G-9``) → {RankingType: value}."""
    out: dict[str, int] = {}
    for ch, num in _DEMO_RE.findall(snap or ""):
        rt = _DEMO_CHARS.get(ch.upper())
        if rt is not None:
            out[rt] = int(num)
    return out


def _demographics_by_civ(save: dict) -> dict[str, dict[str, int]]:
    """Per-civ ranking values as Unciv's Demographics screen reads them: the turn-start
    snapshot recorded in ``statsHistory`` at the current turn, else the latest recorded
    one. These lag the live rankings by design (frozen at the last completed turn), which
    is why the demographics window must use them rather than the live ``ranking`` values."""
    turns = int(save.get("turns") or 0)
    out: dict[str, dict[str, int]] = {}
    for civ in save.get("civilizations") or []:
        name = civ.get("civName")
        hist = civ.get("statsHistory")
        if not name or not isinstance(hist, dict) or not hist:
            continue
        snap = hist.get(str(turns))
        if not isinstance(snap, str):
            try:
                latest = max(hist.keys(), key=lambda k: int(k))
            except (ValueError, TypeError):
                continue
            snap = hist.get(latest)
        dec = _decode_demographics(snap if isinstance(snap, str) else "")
        if dec:
            out[name] = dec
    return out


def _build_state(save: dict, game_id: str, *, expose_player_id: bool = False,
                 pid_fallback: dict | None = None, include_native: bool = True,
                 personalize: bool = True, native_overlay=None) -> dict:
    """Denormalize a decoded save into the viewer's spectator-state shape.

    ``expose_player_id`` — добавить ``playerId`` (скрытый игровой userid) на каждую
    нацию civStats. Ставим ТОЛЬКО на гейтимом by-name роуте: core-гейт по нему
    резолвит показываемый ник (сайт/тг, обрезка по роли зрителя) и ВЫРЕЗАЕТ
    playerId из ответа. На by-id роуте (не гейтится) playerId не отдаём."""
    # Старые игры хранят скорость (напр. Multiplayer-iron-4.5.2fix), которую RekMOD
    # давно выпилил из Speeds.json → нативный движок падает NPE в setGlobalTransients
    # (ruleset.speeds[speed]!!), и вся стата/защита пропадает. Как команда spectate
    # (она ставит игре валидную скорость), ремапим недоступную скорость на ближайшую
    # валидную ТОЛЬКО для входа движка (на отдаваемые данные не влияет).
    save = copy.deepcopy(save)
    needs_native = include_native and native_overlay is None
    native_save = copy.deepcopy(save) if needs_native else save
    from app.game.engines import variant_for_save
    if needs_native and variant_for_save(native_save) == "official":
        _remap_speed_for_engine(native_save)
    # Encode the ORIGINAL save for the native engine (it reads/migrates its own boxed
    # format), then normalise boxed primitives in place for the Python denormalizers.
    daemon_save_str = encode_save(native_save) if needs_native else None
    _unbox_save(save)
    tile_map = save.get("tileMap") or {}
    map_params = tile_map.get("mapParameters") or {}
    map_size = map_params.get("mapSize") or {}
    owners = _tile_owner_by_position(save)
    worked = _worked_positions(save)

    tiles = []
    for tile in tile_map.get("tileList") or []:
        if not isinstance(tile, dict):
            continue
        # libGDX Json omits `position` when it equals the default Vector2(0,0),
        # so a missing position means the origin tile (0, 0).
        pos = tile.get("position") or {}
        x, y = pos.get("x", 0), pos.get("y", 0)
        tiles.append({
            "x": x,
            "y": y,
            "baseTerrain": tile.get("baseTerrain") or "",
            "terrainFeatures": list(tile.get("terrainFeatures") or []),
            "resource": tile.get("resource"),
            "resourceAmount": tile.get("resourceAmount") or 0,
            "improvement": tile.get("improvement"),
            # Unciv Tile.improvementIsPillaged / roadIsPillaged — libGDX Json omits
            # false defaults, so a set key means the improvement/road is pillaged.
            "improvementIsPillaged": bool(tile.get("improvementIsPillaged")),
            "roadIsPillaged": bool(tile.get("roadIsPillaged")),
            "naturalWonder": tile.get("naturalWonder"),
            "roadStatus": tile.get("roadStatus"),
            "owningCiv": owners.get((x, y)),
            "worked": (x, y) in worked,
            # Civs that have ever revealed this tile (Unciv Tile.exploredBy) — drives
            # per-nation fog of war in the viewer's vision mode.
            "exploredBy": list(tile.get("exploredBy") or []),
            "hasBottomRiver": bool(tile.get("hasBottomRiver")),
            "hasBottomLeftRiver": bool(tile.get("hasBottomLeftRiver")),
            "hasBottomRightRiver": bool(tile.get("hasBottomRightRiver")),
        })

    game_params = save.get("gameParameters") or {}
    mods = [m for m in (game_params.get("mods") or []) if m]

    cities = _extract_cities(save)
    units = _extract_units(save)
    civ_stats = _civ_economy(save)
    religions = _religions(save)
    # Telegram nick per nation (save playerId -> core-service user card), if known.
    # + playerId (только при expose_player_id) — core-гейт резолвит по нему сайт-ник
    # и обрезку по роли зрителя, затем вырезает playerId.
    id_to_name = _player_id_to_name() if personalize else {}
    for civ in save.get("civilizations") or []:
        name = civ.get("civName")
        # В живом сейве playerId у текущего игрока иногда отсутствует — фолбэк из
        # последнего бэкапа (маппинг нация→playerId стабилен в пределах партии).
        pid = str(civ.get("playerId") or "") or (pid_fallback or {}).get(name, "")
        if name not in civ_stats or not pid:
            continue
        if id_to_name.get(pid):
            civ_stats[name]["player"] = id_to_name[pid]
        if expose_player_id and personalize:
            civ_stats[name]["playerId"] = pid
    # Per-turn income / net happiness + policy timing, resources and per-city plate
    # numbers — all exact, from the native Unciv engine (the real game code headless).
    # If the engine is unavailable these fields are simply absent (no approximation).
    try:
        try:
            income = (native_overlay if native_overlay is not None else
                      compute_income_native(daemon_save_str)) if include_native else None
        except Exception:
            income = None
        # {(owner, "x,y"): {growth, starve, production, strength}} from the native
        # engine, to overlay exact per-city plate numbers onto the city list below.
        city_stats: dict[tuple[str, str], dict] = {}
        # Authoritative native unit state includes barbarians independently of
        # economy rows. Match the unit name too: a naval escort can share its
        # owner's tile with an embarked civilian without itself being embarked.
        embarked = {
            (owner, unit["x"], unit["y"], unit["name"])
            for owner, rows in ((income or {}).get("__embarkedUnits__") or {}).items()
            for unit in rows
        }
        # Turn-snapshot ranking values (Demographics screen) from the save's statsHistory.
        demo_by_civ = _demographics_by_civ(save)
        for name, inc in (income or {}).items():
            if name in civ_stats:
                if "visibleTiles" in inc:
                    civ_stats[name]["visibleTiles"] = list(inc["visibleTiles"])
                civ_stats[name]["income"] = {
                    "gold": int(inc.get("gold", 0)),
                    "science": int(inc.get("science", 0)),
                    "culture": int(inc.get("culture", 0)),
                    "faith": int(inc.get("faith", 0)),
                    "happiness": int(inc.get("happiness", 0)),
                }
                # Native engine also returns exact policy timing + strategic resources.
                if "prophetFaithCost" in inc:
                    civ_stats[name]["prophetFaithCost"] = int(inc["prophetFaithCost"])
                if "policyTurns" in inc:
                    civ_stats[name]["policyTurns"] = int(inc["policyTurns"])
                if "resources" in inc:
                    civ_stats[name]["resources"] = {
                        k: int(v) for k, v in (inc.get("resources") or {}).items()
                    }
                # Exact turns-to-research per not-yet-researched tech (native turnsToTech).
                if "techTurns" in inc:
                    civ_stats[name]["techTurns"] = {
                        k: int(v) for k, v in (inc.get("techTurns") or {}).items()
                    }
                # Owner era — drives era-variant improvement/city/embark textures.
                if inc.get("era"):
                    civ_stats[name]["era"] = str(inc["era"])
                # Rankings screen (per-stat values + alive/major flags).
                if "ranking" in inc:
                    civ_stats[name]["ranking"] = {
                        k: int(v) for k, v in (inc.get("ranking") or {}).items()
                    }
                    civ_stats[name]["alive"] = bool(inc.get("alive", True))
                    civ_stats[name]["major"] = bool(inc.get("major", False))
                    # Demographics uses frozen turn-snapshot values (per-stat fallback to
                    # the live ranking when a stat is missing from the snapshot).
                    dem = demo_by_civ.get(name)
                    if dem:
                        civ_stats[name]["demographics"] = dem
            for xy, cs in (inc.get("cities") or {}).items():
                city_stats[(name, xy)] = cs
        # Overlay exact growth/starvation/production/strength onto each city plate.
        for city in cities:
            cs = city_stats.get((city.get("owner"), f"{city.get('x')},{city.get('y')}"))
            if cs:
                # Enrich only from this city's native record; no new access path.
                for key in ("id", "productionQueue", "buildingDetails", "productionCatalog", "specialistDetails", "greatPeople",
                            "religion", "borderExpansion", "religionDetails"):
                    if key in cs:
                        city[key] = cs[key]
                if "productionQueue" in cs:
                    city["construction"] = (dict(cs["productionQueue"][0])
                                            if cs["productionQueue"] else None)
                city["growthTurns"] = int(cs.get("growth", -1))
                city["starvationTurns"] = int(cs.get("starve", -1))
                city["productionTurns"] = int(cs.get("production", -1))
                city["strength"] = int(cs.get("strength", -1))
                city["health"] = int(cs.get("health", -1))
                city["maxHealth"] = int(cs.get("maxHealth", -1))
        # Real per-tile yield (owning city's exact stats) for the yields overlay;
        # neutral tiles keep their base yield (computed on the frontend).
        tile_yields = (income or {}).get("__tileYields__") or {}
        tile_yields_no_resource = (income or {}).get("__tileYieldsWithoutResource__") or {}
        if tile_yields:
            for tile in tiles:
                ry = tile_yields.get(f"{tile.get('x')},{tile.get('y')}")
                if ry:
                    tile["realYield"] = {
                        k: int(v) for k, v in ry.items()
                    }
                no_resource = tile_yields_no_resource.get(f"{tile.get('x')},{tile.get('y')}")
                if no_resource is not None:
                    tile["realYieldWithoutResource"] = {k: int(v) for k, v in no_resource.items()}
        for unit in units:
            if (unit.get("owner"), unit.get("x"), unit.get("y"), unit.get("name")) in embarked:
                unit["embarked"] = True
    except Exception:  # partial/invalid native overlay is not a cacheable success
        income = None

    return {
        "nativeStatus": ("ready" if income is not None else "unavailable") if include_native else "pending",
        "gameId": game_id,
        "turn": int(save.get("turns") or 0),
        "mapWidth": map_size.get("width") or 0,
        "mapHeight": map_size.get("height") or 0,
        "worldWrap": bool(map_params.get("worldWrap", False)),
        "baseRuleset": game_params.get("baseRuleset"),
        "mods": mods,
        "tiles": tiles,
        "units": units,
        "cities": cities,
        "attacks": _civ_attacks(save),
        "civs": _player_civs(save),
        "civStats": civ_stats,
        "religions": religions,
        "currentPlayer": save.get("currentPlayer"),
        "diplomacy": _diplomacy(save),
        "politics": _politics(save),
        "trades": _active_trades(save),
        "pendingTrades": _pending_trades(save),
        "notifications": _notifications(save),
    }


# ---------------------------------------------------------------------------
# Game/turn browser for the web viewer's dropdown + turn switcher.
#
# A "game" here is a per-game backup folder (the same set /spectate offers). Each
# archive is named ``{turn}_{nation}_{ts}.tar.gz`` and carries the game's save
# (UUID-named) inside. If that UUID still has a live save in MultiplayerFiles the
# game is "current" (in data) and the viewer can load the live state directly;
# otherwise only past turns from backups are available.
# ---------------------------------------------------------------------------


def _natural_key(s: str) -> list:
    """Alphanumeric sort key: split into text/number chunks so within one name family
    the digits sort numerically (game1, game2, …, game12 — not game1, game12, game2)."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


@browser.get("/games", summary="Games available to spectate (backup folders)")
async def list_games():
    base = Path(settings.get_backup_path())
    if not base.is_dir():
        return {"games": []}
    names = sorted(
        (d.name for d in base.iterdir()
         if d.is_dir() and d.name not in _RESERVED_FOLDERS and _is_spectatable(d.name)),
        key=_natural_key,
        reverse=True,  # newest/highest first (game29 … game1)
    )
    return {"games": names}


# core проверяет права (админ/модер, не участник) и ставит доверенный заголовок,
# разрешающий смотреть активную игру. Наружу game-service не смотрит (api_key),
# так что заголовок подделать неоткуда.
def _spectate_allowed(name: str, request: Request) -> bool:
    return _is_spectatable(name) or request.headers.get("X-Allow-Active") == "1"


def _game_detail(
    name: str,
    request: Request,
    rotate: bool = Query(False, description="Подмешать снапшоты из ротации "
                         "(rotate/{name}); точные копии архивов берутся из ротации"),
):
    if not _spectate_allowed(name, request):
        raise HTTPException(status_code=403, detail="Game is not finished")
    folder = _backup_folder(name)
    uuid, host = _current_source(folder)
    rot = _rotate_folder(name) if rotate else None
    snapshots = _merged_snapshots(folder, rot) if rot else _snapshots_of(folder)
    return {
        "manifestRevision": hashlib.sha256(json.dumps(snapshots, sort_keys=True).encode()).hexdigest(),
        "name": name,
        "turns": _turns_of(folder),          # legacy: уникальные номера ходов
        # полная хронология (с рестартами); с rotate — вместе с ротацией
        "snapshots": snapshots,
        "currentGameId": uuid,
        "hasCurrent": bool(uuid and (host or _has_live_save(uuid))),
        "hasRotate": _rotate_folder(name) is not None,
    }


@browser.get("/games/{name}", summary="Versioned snapshot manifest")
async def game_detail(name: str, request: Request, rotate: bool = Query(False)):
    try:
        return await io_lane.run(_game_detail, name, request, rotate)
    except Busy:
        raise HTTPException(status_code=503, detail="Replay preparation busy")


async def _artifact_state(save, game_id, *, part="full", snapshot_id=None,
                          expose=False, fallback=None, artifact_revision=None):
    digest = await io_lane.run(save_identity, save)
    if snapshot_id and snapshot_id != digest:
        raise HTTPException(status_code=409, detail="Snapshot changed; reload scene")
    from app.game.engines import variant_for_save
    try:
        variant = await io_lane.run(variant_for_save, save, game_id)
    except (ValueError, KeyError, OSError) as exc:
        raise HTTPException(status_code=503, detail=f"Replay engine unavailable: {exc}")
    # Ensure native dispatch also receives UUID when legacy projection omitted it.
    if not save.get("gameId") and game_id:
        save = dict(save, gameId=game_id)
    revision = await io_lane.run(engine_revision, variant) if variant != "official" else await io_lane.run(engine_revision)
    if artifact_revision and artifact_revision != revision:
        raise HTTPException(status_code=409, detail="Engine revision changed; reload scene")
    def build_staged(publish):
        native_save = copy.deepcopy(save)
        if variant == "official":
            _remap_speed_for_engine(native_save)
        def state_for(income, status):
            if engine_revision(variant) != revision:
                raise RuntimeError("Engine revision changed during preparation")
            result = _build_state(save, "", personalize=False, native_overlay=income)
            result.update(snapshotId=digest, artifactRevision=revision,
                          detailsStatus=status)
            if result["nativeStatus"] != "ready":
                raise RuntimeError("Native overlay unavailable")
            return result
        def core_ready(income):
            publish(state_for(income, "pending"))
        income = compute_income_native(encode_save(native_save), on_core=core_ready)
        if income is None:
            raise RuntimeError("Native details unavailable")
        return state_for(income, "ready")
    def build():
        result = _build_state(save, "", include_native=part == "full", personalize=False)
        result.update(snapshotId=digest, artifactRevision=revision)
        # A first preparation may install a ruleset. Never persist under its old
        # fingerprint; the next request will retry against the installed revision.
        if part == "full" and (engine_revision(variant) if variant != "official" else engine_revision()) != revision:
            result["nativeStatus"] = "unavailable"
        return result
    if part in ("core", "details"):
        try:
            state = await staged_artifacts.get(f"{SCHEMA}:{digest}:{revision}", part, build_staged)
        except RuntimeError as exc:
            if isinstance(exc, Busy):
                raise
            raise HTTPException(status_code=503, detail="Replay native preparation failed",
                                headers={"Retry-After": "2"}) from exc
        # A legacy full cache hit is a complete details response.
        if part == "details":
            state["detailsStatus"] = "ready"
    else:
        state = await artifacts.get(f"{SCHEMA}:{digest}:{revision}:{part}", build,
                                    native_lane if part == "full" else io_lane)
    if part == "full":
        state.pop("detailsStatus", None)  # legacy metadata remains producer-independent
    state["gameId"] = game_id
    def personalize():
        names = _player_id_to_name()
        for civ in save.get("civilizations") or []:
            name = civ.get("civName")
            target = state.get("civStats", {}).get(name)
            pid = str(civ.get("playerId") or "") or (fallback or {}).get(name, "")
            if target is not None and pid:
                if names.get(pid):
                    target["player"] = names[pid]
                if expose:
                    target["playerId"] = pid
        return state
    return await io_lane.run(personalize)


@browser.get("/games/{name}/state", summary="Snapshot-bound scene or full spectator state")
async def game_state(
    name: str, request: Request,
    turn: str = Query(...), snap: int | None = Query(None),
    rfile: str | None = Query(None),
    part: Literal["scene", "core", "details", "full"] = Query("full"),
    snapshotId: str | None = Query(None),
    artifactRevision: str | None = Query(None),
    response: Response = None,
):
    started = time.monotonic()
    if not _spectate_allowed(name, request):
        raise HTTPException(status_code=403, detail="Game is not finished")
    # Plain defaults also support legacy internal Python callers/tests.
    part = part if isinstance(part, str) else "full"
    snapshotId = snapshotId if isinstance(snapshotId, str) else None
    artifactRevision = artifactRevision if isinstance(artifactRevision, str) else None
    folder = _backup_folder(name)
    fallback = None
    try:
        if rfile:
            rot = _rotate_folder(name)
            save = await io_lane.run(_extract_rotate_save, rot, rfile)
            path, gid = rot / rfile, f"{name}~{rfile}"
        elif turn == "current":
            # Completed archives do not need an external host to render Current.
            if _session_statuses().get(name) in _ENDED_STATUSES:
                paths = await io_lane.run(_archives, folder)
                if not paths:
                    raise HTTPException(status_code=404, detail="No archived snapshot")
                path = paths[-1]
                save = await io_lane.run(_decode_archive, path)
                gid = str(save.get("gameId") or name)
            else:
                save, gid, path = await _load_current(folder)
                fallback = await io_lane.run(_civ_player_ids_from_backup, folder)
        elif snap is not None:
            save = await io_lane.run(_extract_backup_save_by_idx, folder, snap)
            path = (await io_lane.run(_archives, folder))[snap]
            gid = f"{name}#{snap}"
        else:
            if not turn.isdigit():
                raise HTTPException(status_code=400, detail="turn must be a number or 'current'")
            save = await io_lane.run(_extract_backup_save, folder, int(turn))
            path = next((p for p in await io_lane.run(_archives, folder)
                         if p.name.split("_", 1)[0] == turn), None)
            gid = f"{name}@{turn}"
        state = await _artifact_state(save, gid, part=part, snapshot_id=snapshotId,
                                      expose=True, fallback=fallback, artifact_revision=artifactRevision)
    except (Busy, asyncio.TimeoutError):
        raise HTTPException(status_code=503, detail="Replay preparation busy", headers={"Retry-After": "2"})
    if response is not None:
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Server-Timing"] = f'replay;dur={(time.monotonic() - started) * 1000:.1f}'
    state = _with_saved_at(state, path)
    if response is not None:
        payload = await io_lane.run(json.dumps, state, ensure_ascii=False, separators=(",", ":"))
        return Response(payload, media_type="application/json",
                        headers={k: v for k, v in response.headers.items() if k != "content-length"})
    return state


@browser.get("/games/{name}/deaths", summary="Боевые потери до выбранного шага реплея")
async def game_deaths(
    name: str,
    request: Request,
    turn: str = Query(..., description='Номер хода или "current"'),
    snap: int | None = Query(None, description="idx снапшота (как в /state)"),
    rfile: str | None = Query(None, description="архив ротации (как в /state)"),
):
    """Логика /deaths (пропавшие боевые юниты между бэкапами), но до выбранного
    снапшота: итог по владельцам + потери за ход этого снапшота."""
    import asyncio
    from app.services import deaths_timeline as dt
    if not _spectate_allowed(name, request):
        raise HTTPException(status_code=403, detail="Game is not finished")
    folder = _backup_folder(name)
    archives = _archives(folder)
    last_frame = None
    if rfile:
        rot = _rotate_folder(name)
        await io_lane.run(_extract_rotate_save, rot, rfile)  # валидация имени/наличия (404/400)
        sel = rot / rfile
        cutoff = sel.stat().st_mtime
        base = [p for p in archives if p.stat().st_mtime < cutoff]
        tail = [sel]
    elif turn == "current":
        base, tail = archives, []
        save, _, _ = await _load_current(folder)
        last_frame = dt.frame_from_save(save, None)
    else:
        if snap is not None:
            if snap < 0 or snap >= len(archives):
                raise HTTPException(status_code=404, detail=f"No snapshot #{snap}")
            sel = archives[snap]
        else:
            if not turn.isdigit():
                raise HTTPException(status_code=400, detail="turn must be a number or 'current'")
            sel = next((p for p in archives if p.name.split("_", 1)[0] == turn), None)
            if sel is None:
                raise HTTPException(status_code=404, detail=f"No backup for turn {turn}")
        cutoff = sel.stat().st_mtime
        base = [p for p in archives if p.stat().st_mtime < cutoff and p != sel]
        tail = [sel]

    def _frames():
        fr = [dt.archive_frame(p) for p in base + tail]
        if last_frame is not None:
            fr.append(last_frame)
        return dt.compute(fr)

    return await io_lane.run(_frames)


@browser.get("/games/{name}/accumulated", summary="Raw accumulated ranking history through a replay step")
async def game_accumulated(
    name: str,
    request: Request,
    turn: str = Query(..., description='Turn number or "current"'),
    snap: int | None = Query(None),
    rfile: str | None = Query(None),
):
    """Uses the same spectator authorization and selection precedence as /state.

    Both main and rotation archives establish eligibility; unlike the UI's merged
    snapshot listing, do not deduplicate turn/nation across resets. No player IDs
    or nicknames are emitted, so the core's ordinary gated proxy is sufficient.
    """
    import asyncio
    from app.services import accumulated_timeline as at
    if not _spectate_allowed(name, request):
        raise HTTPException(status_code=403, detail="Game is not finished")
    folder = _backup_folder(name)
    archives = _archives(folder)
    rot = _rotate_folder(name)
    all_archives = archives + (_archives(rot) if rot else [])
    last_frame = None
    if rfile:
        await io_lane.run(_extract_rotate_save, rot, rfile)  # same path/name validation as /state
        selected = rot / rfile
    elif turn == "current":
        save, _, _ = await _load_current(folder)
        last_frame = at.frame_from_save(save)
        selected = None
    elif snap is not None:
        if snap < 0 or snap >= len(archives):
            raise HTTPException(status_code=404, detail=f"No snapshot #{snap}")
        selected = archives[snap]
    else:
        if not turn.isdigit():
            raise HTTPException(status_code=400, detail="turn must be a number or 'current'")
        selected = next((p for p in archives if p.name.split("_", 1)[0] == turn), None)
        if selected is None:
            raise HTTPException(status_code=404, detail=f"No backup for turn {turn}")
    if selected is not None:
        cutoff = selected.stat().st_mtime_ns
        all_archives = [p for p in all_archives if p.stat().st_mtime_ns < cutoff]
    all_archives.sort(key=lambda p: p.stat().st_mtime_ns)
    if selected is not None:
        all_archives.append(selected)

    def calculate():
        frames = [at.archive_frame(p) for p in all_archives]
        if last_frame is not None:
            frames.append(last_frame)
        return at.compute(frames)

    return await io_lane.run(calculate)


def _with_saved_at(state: dict, path: Path | None) -> dict:
    """Время сохранения снапшота (mtime файла, epoch-мс) — для подписи в реплее."""
    try:
        state["savedAt"] = int(path.stat().st_mtime * 1000) if path else None
    except OSError:
        state["savedAt"] = None
    return state
