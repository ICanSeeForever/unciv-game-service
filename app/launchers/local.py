"""Local game launcher — runs Unciv.jar as a subprocess."""
import asyncio
import io
import os
import re
import shutil
import zipfile
from pathlib import Path

import httpx

from app.config import settings
from app.launchers.base import GameLauncher


class LocalGameLauncher(GameLauncher):
    @property
    def jar_path(self) -> str:
        return settings.unciv_jar_path

    async def update(self, jar_url: str) -> None:
        """Скачать zip из jar_url и распаковать Unciv.jar.

        Если на диске уже лежит джарка ровно этой версии — скачивание
        пропускаем. Версию сверяем по маркеру (jar_url) рядом с данными игры
        (persistent-том civ_path, переживает деплой). Так повторные старты при
        актуальной джарке мгновенны, а медленная закачка с GitHub не держит
        эксклюзивный старт-lock и не блокирует создание игр.
        """
        jar_path = Path(self.jar_path)
        marker = Path(settings.civ_path) / ".unciv_jar_version"
        if jar_path.exists() and marker.exists():
            try:
                if marker.read_text(encoding="utf-8").strip() == jar_url.strip():
                    print(f"Unciv.jar уже актуален ({jar_url}) — скачивание пропущено")
                    return
            except OSError:
                pass

        async with httpx.AsyncClient(follow_redirects=True, timeout=300) as client:
            resp = await client.get(jar_url)
            resp.raise_for_status()
            data = resp.content

        with zipfile.ZipFile(io.BytesIO(data)) as z:
            jar_entries = [n for n in z.namelist() if n.endswith(".jar")]
            if not jar_entries:
                raise RuntimeError("No .jar found in downloaded zip")
            jar_path.parent.mkdir(parents=True, exist_ok=True)
            jar_path.write_bytes(z.read(jar_entries[0]))

        # Маркер версии — только после успешной распаковки.
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(jar_url.strip(), encoding="utf-8")
        except OSError:
            pass

    async def clone_mod(self, mod_git_url: str) -> None:
        """Fresh-clone the mod into the Unciv mods directory, wiping any existing copy.

        mod_git_url format: https://github.com/Owner/Repo-name/tree/branch
        Mod directory name is derived from the repo name (hyphens → spaces).
        """
        parts = mod_git_url.split("/tree/")
        repo_url = parts[0].rstrip("/") + ".git"
        branch = parts[1] if len(parts) > 1 else "main"

        repo_name = repo_url.removesuffix(".git").rstrip("/").rsplit("/", 1)[-1]
        mod_name = repo_name.replace("-", " ")

        mods_dir = Path(self.jar_path).parent / "mods"
        # Полностью чистим mods: в игре ровно один рулсет-мод, чтобы рулсеты от
        # прошлых игр (в т.ч. другого типа — G&K) не подмешивались.
        if mods_dir.exists():
            shutil.rmtree(mods_dir)
        mods_dir.mkdir(parents=True, exist_ok=True)
        mod_dir = mods_dir / mod_name
        # Git --branch does not accept a commit SHA. Fetch pinned revisions
        # explicitly so creation uses the same ruleset as metadata/replays.
        if re.fullmatch(r"[0-9a-fA-F]{40}", branch):
            commands = [
                ["git", "init", str(mod_dir)],
                ["git", "-C", str(mod_dir), "fetch", "--depth", "1", repo_url, branch],
                ["git", "-C", str(mod_dir), "checkout", "--detach", "FETCH_HEAD"],
            ]
        else:
            commands = [["git", "clone", "--branch", branch, "--depth", "1",
                         repo_url, str(mod_dir)]]
        for command in commands:
            proc = await asyncio.create_subprocess_exec(
                *command, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            stdout, _ = await proc.communicate()
            output = stdout.decode("utf-8", errors="replace").strip()
            print(f"Mod install ({mod_name}): {output}")
            if proc.returncode != 0:
                raise RuntimeError(f"git mod installation failed:\n{output}")

        # Mods may inherit speeds and other omitted tables from built-in rulesets.
        self._extract_builtin_jsons()
        await self._publish_mod(mod_dir)

    async def _publish_mod(self, mod_dir: Path) -> None:
        """Publish only a complete clone and retain it for later classic replays."""
        (mod_dir / ".unciv-mod-ready").touch()
        from app.game.native_stats import sync_live_mod_snapshots
        await asyncio.to_thread(sync_live_mod_snapshots)

    async def prepare_builtin_ruleset(self) -> None:
        """Подготовить игру на встроенном базовом рулсете (Vanilla / G&K) — без мода.

        В console-режиме (``--creategame``) Unciv читает встроенные рулсеты НЕ из
        jar, а с ДИСКА рядом с jar: ``getRulesetFile`` = ``FileHandle("jsons/…")``
        (RulesetCache.kt). Без этой папки рулсет грузится без ``speeds`` → краш на
        ``ruleset.speeds.first()``. Поэтому выкладываем ``jsons/`` прямо из jar
        (версии совпадают). Мод-папка при этом не нужна — чистим mods.
        """
        jar_dir = Path(self.jar_path).parent
        mods_dir = jar_dir / "mods"
        if mods_dir.exists():
            shutil.rmtree(mods_dir)
        mods_dir.mkdir(parents=True, exist_ok=True)
        self._extract_builtin_jsons()

    def _extract_builtin_jsons(self) -> None:
        """Refresh defaults from the selected jar without touching installed mods."""
        jar_dir = Path(self.jar_path).parent
        jsons_dir = jar_dir / "jsons"
        if jsons_dir.exists():
            shutil.rmtree(jsons_dir)
        count = 0
        with zipfile.ZipFile(self.jar_path) as z:
            for entry in z.namelist():
                if entry.startswith("jsons/") and not entry.endswith("/"):
                    dst = jar_dir / entry
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(z.read(entry))
                    count += 1
        if count == 0:
            raise RuntimeError("no builtin jsons/ found in Unciv.jar")
        print(f"Prepared builtin rulesets from jar: {count} json files")

    async def launch(self, config: dict) -> str:
        cfg_path = self._write_config_tmp(config)
        jar_dir = str(Path(self.jar_path).parent)
        try:
            proc = await asyncio.create_subprocess_exec(
                "java", "-jar", self.jar_path,
                f"--creategame={cfg_path}",
                cwd=jar_dir,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            stdout, _ = await proc.communicate()
            output = stdout.decode("utf-8", errors="replace")
            if proc.returncode != 0:
                raise RuntimeError(f"Unciv.jar exited {proc.returncode}:\n{output}")
            return output
        finally:
            try:
                os.unlink(cfg_path)
            except OSError:
                pass
