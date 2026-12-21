"""Unpublished duel generation. This module has deliberately no network/upload API.

The caller runs map checks before replacement, after replacement, and on final
native save; only then may its separate publication path upload final payloads.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from typing import Any

from app.services.duel_wonder_policy import (
    POLICY_PATH, SOURCE_ORDER, DuelNativeError, DuelWonderConfigurationError, DuelWonderRetry,
    WonderPolicy, build_plan, event, load_policy,
)

_SOURCE_DIR = Path(__file__).resolve().parents[1] / "game" / "native_engine"


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DuelNativeError(f"Missing/invalid native artifact: {path.name}") from exc


def _write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")


def checker_projection(staged: dict) -> dict:
    """Save-shaped read-only projection of pre-unit native start markers.

    The artificial civilian slots exist ONLY in this copied Python checker view.
    They never go back to the JVM, into the final save or the preview.
    """
    result = copy.deepcopy(staged)
    tiles = result.get("tileMap", {}).get("tileList", [])
    by_position = {(t.get("position", {}).get("x", 0), t.get("position", {}).get("y", 0)): t
                   for t in tiles}
    starts = result.get("tileMap", {}).get("startingLocations", [])
    assigned = set()
    for start in starts:
        nation = start.get("nation")
        if not nation or nation in assigned:
            continue
        position = start.get("position", start.get("location", {}))
        tile = by_position.get((position.get("x", 0), position.get("y", 0)))
        if tile is None:
            raise DuelNativeError("Native starting location refers to a missing tile")
        if tile.get("civilianUnit"):
            raise DuelNativeError("Pre-initialization checkpoint unexpectedly contains a civilian unit")
        tile["civilianUnit"] = {"name": "Settler", "owner": nation}
        assigned.add(nation)
    return result


@dataclass(frozen=True)
class DuelFinalGame:
    game_id: str
    save_dict: dict
    save_text: str
    preview_text: str


class DuelStagedGenerator:
    """One exact engine/ruleset snapshot, many unpublished retry sessions."""

    def __init__(self, *, jar_path: str | Path, policy_path: str | Path = POLICY_PATH,
                 timeout: float = 240, temp_root: str | Path | None = None):
        self.jar_path = Path(jar_path).resolve()
        self.policy: WonderPolicy = load_policy(policy_path)  # fatal before any generation
        self.timeout = timeout
        self.temp_root = str(temp_root) if temp_root is not None else None
        self._tmp = None
        self.root: Path | None = None
        self.engine_digest = ""
        self.rules_digest = ""
        self._sessions = 0

    async def __aenter__(self) -> "DuelStagedGenerator":
        self._tmp = tempfile.TemporaryDirectory(prefix="unciv-duel-stage-", dir=self.temp_root)
        self.root = Path(self._tmp.name)
        try:
            preparation = asyncio.create_task(asyncio.to_thread(self._prepare_files))
            try:
                await asyncio.shield(preparation)
            except BaseException:
                # A cancelled to_thread keeps running: join it before deleting its directory.
                await preparation
                raise
            sources = [_SOURCE_DIR / name for name in (
                "DuelStaging.java", "DuelWonder.java", "DuelPolicyBridge.java")]
            if not all(path.is_file() for path in sources):
                raise DuelNativeError("Native duel staging sources are missing")
            await self._run("javac", "-cp", str(self.root / "engine.jar"), "-d",
                            str(self.root / "classes"), *(str(p) for p in sources))
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    def _prepare_files(self) -> None:
        assert self.root is not None
        jar = self.root / "engine.jar"
        shutil.copyfile(self.jar_path, jar)
        digest = hashlib.sha256()
        with jar.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        self.engine_digest = digest.hexdigest()
        with zipfile.ZipFile(jar) as archive:
            count = 0
            for member in archive.infolist():
                path = Path(member.filename)
                if (not member.is_dir() and path.parts and path.parts[0] == "jsons"
                        and not path.is_absolute() and ".." not in path.parts):
                    target = self.root / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.read(member))
                    count += 1
            if count == 0:
                raise DuelNativeError("Selected engine has no builtin jsons")
        mods = self.jar_path.parent / "mods"
        if mods.exists():
            shutil.copytree(mods, self.root / "mods", ignore=shutil.ignore_patterns(".git"))
        else:
            (self.root / "mods").mkdir()
        digest = hashlib.sha256()
        for folder in ("jsons", "mods"):
            for path in sorted((self.root / folder).rglob("*.json")):
                digest.update(str(path.relative_to(self.root)).encode())
                digest.update(b"\0")
                digest.update(path.read_bytes())
                digest.update(b"\0")
        self.rules_digest = digest.hexdigest()
        (self.root / "classes").mkdir()

    async def _run(self, *args: str) -> str:
        if self.root is None:
            raise DuelNativeError("Staging generator is not open")
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=self.root, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), self.timeout)
        except BaseException:
            if proc.returncode is None:
                proc.kill()
            await proc.communicate()
            raise
        output = stdout.decode("utf-8", errors="replace")
        if (proc.returncode == 2 and "DuelStaging" in args and "stage" in args
                and any(line.startswith("DUEL_STAGE_RETRY_JSON=") for line in output.splitlines())):
            raise DuelWonderRetry("Native map lacks unique starting locations", audit=[event(
                "stage_rejected", "Карта отклонена: нет однозначных стартовых позиций",
                "Map rejected: starting locations missing or ambiguous",
                reason="missing_or_ambiguous_starts")])
        if proc.returncode:
            # Native diagnostics may contain map information: retain on exception only,
            # never print into public task logs. Pipeline must sanitize errors.
            raise DuelNativeError(f"Native command {args[0]} failed ({proc.returncode}): {output[-4000:]}")
        return output

    async def _java(self, cls: str, *args: str) -> str:
        assert self.root is not None
        return await self._run("java", "-Xmx768m", "-Djava.awt.headless=true", "-cp",
                               os.pathsep.join((str(self.root / "classes"), str(self.root / "engine.jar"))),
                               cls, *args)

    async def stage(self, config: dict, *, seed: int) -> "DuelStagedSession":
        if self.root is None:
            raise DuelNativeError("Staging generator is not open")
        if type(seed) is not int:
            raise DuelWonderConfigurationError("Map seed must be an integer")
        self._sessions += 1
        directory = self.root / f"attempt-{self._sessions}"
        directory.mkdir(mode=0o700)
        selected = copy.deepcopy(config)
        selected.setdefault("mapParameters", {})["seed"] = seed
        # Native staging never authenticates; do not even pass server credentials.
        selected.pop("serverPassword", None)
        config_path = directory / "config.json"
        _write_json(config_path, selected)
        await self._java("DuelStaging", "stage", str(config_path), str(directory))
        staged_path = directory / "staged.json"
        staged = _read_json(staged_path)
        await self._java("DuelPolicyBridge", "inspect", str(staged_path), str(directory))
        wonders = _read_json(directory / "wonders.json")
        session = DuelStagedSession(self, directory, staged_path, config_path,
                                    staged, wonders, seed)
        session.audit.append(event(
            "stage_ready", "Карта сгенерирована без публикации и открытий",
            "Map staged without publication or discoveries",
            seed=seed, game_id=staged.get("gameId"), engine_sha256=self.engine_digest,
            ruleset_snapshot_sha256=self.rules_digest, policy_sha256=self.policy.digest,
            base_ruleset=staged.get("gameParameters", {}).get("baseRuleset", "Civ V - Gods & Kings"),
            mods=staged.get("gameParameters", {}).get("mods", [])))
        # Validate config/effective names immediately, even if a map contains no sources.
        from app.services.duel_wonder_policy import effective_weights
        effective_weights(self.policy, wonders)
        return session

    async def __aexit__(self, *_: Any) -> None:
        if self._tmp is not None:
            await asyncio.to_thread(self._tmp.cleanup)
        self._tmp = None
        self.root = None


class DuelStagedSession:
    def __init__(self, generator: DuelStagedGenerator, directory: Path, staged_path: Path,
                 config_path: Path, staged: dict, wonders: list[dict], seed: int):
        self.generator = generator
        self.directory = directory
        self.staged_path = staged_path
        self._original_path = staged_path
        self.config_path = config_path
        self._staged = staged
        self.wonders = wonders
        self.seed = seed
        self.audit: list[dict] = []
        self._replaced = False
        self._finalized = False

    @property
    def checker_save(self) -> dict:
        return checker_projection(self._staged)

    async def replace_wonders(self) -> None:
        if self._replaced or self._finalized:
            raise DuelNativeError("A staged session may be replaced only once")
        try:
            plan, audit = build_plan(self.generator.policy, self.wonders,
                                     self._staged["tileMap"], seed=self.seed)
        except DuelWonderRetry as exc:
            self.audit.extend(exc.audit)
            raise
        self.audit.extend(audit)
        request_path = self.directory / "replacement-plan.json"
        _write_json(request_path, {"sources": plan, "seed": self.seed,
                                   "forbidden": list(SOURCE_ORDER)})
        output = self.directory / "replacement"
        output.mkdir()
        await self.generator._java("DuelPolicyBridge", "apply", str(self.staged_path),
                                   str(request_path), str(output))
        report = _read_json(output / "result.json")
        self.audit.extend(report.get("audit", []))
        if report.get("status") == "retry":
            raise DuelWonderRetry("Native wonder replacement exhausted/invalid", audit=self.audit)
        if report.get("status") != "ok":
            raise DuelNativeError("Native replacement did not report success")
        replaced_path = output / "replaced.json"
        self._staged = _read_json(replaced_path)
        self.staged_path = replaced_path
        self._replaced = True

    async def finalize(self) -> DuelFinalGame:
        if not self._replaced:
            raise DuelNativeError("Cannot initialize discoveries before native replacement validation")
        if self._finalized:
            raise DuelNativeError("A staged session may be finalized only once")
        output = self.directory / "final"
        output.mkdir()
        await self.generator._java("DuelStaging", "finalize", str(self.staged_path),
                                   str(self.config_path), str(output))
        await self.generator._java("DuelPolicyBridge", "verify", str(self._original_path),
                                   str(self.staged_path), str(output / "game.json"), str(output))
        validation = _read_json(output / "validation.json")
        self.audit.extend(validation.get("audit", []))
        if validation.get("status") == "retry":
            raise DuelWonderRetry("Final native placement invalid after startup", audit=self.audit)
        if validation.get("status") != "ok":
            raise DuelNativeError("Final native validation failed")
        save = _read_json(output / "game.json")
        preview = _read_json(output / "preview.json")
        game_id = save.get("gameId")
        if not isinstance(game_id, str) or not game_id or preview.get("gameId") != game_id:
            raise DuelNativeError("Final native save/preview game IDs differ")
        # Prefer native serialized payloads. JSON itself is also a native-readable
        # save format; exact encoding artifacts are required before publication.
        save_payload = output / "save.txt"
        preview_payload = output / "preview.txt"
        if not save_payload.exists() or not preview_payload.exists():
            raise DuelNativeError("Native finalization did not export serialized save/preview")
        self._finalized = True
        self.audit.append(event("final_ready", "Финальный сейв и preview готовы без публикации",
                                "Final save and preview ready without publication", game_id=game_id))
        return DuelFinalGame(game_id, save, save_payload.read_text(encoding="utf-8"),
                             preview_payload.read_text(encoding="utf-8"))
