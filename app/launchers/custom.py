"""Removable custom distribution: direct JAR, isolated persistent launch directory."""
import asyncio
import io
import hashlib
import os
from pathlib import Path
import zipfile

import httpx

from app.game.engines import CUSTOM, CUSTOM_URL, CUSTOM_SHA256, engine_root, runtime, validate_variant
from app.launchers.local import LocalGameLauncher


class CustomGameLauncher(LocalGameLauncher):
    @property
    def jar_path(self) -> str:
        return str(engine_root() / 'UncivCustom.jar')

    async def update(self, jar_url: str = CUSTOM_URL) -> None:
        validate_variant(CUSTOM, jar_url)
        jar = Path(self.jar_path)
        marker = jar.parent / '.jar-url'
        if jar.is_file() and marker.is_file() and marker.read_text() == CUSTOM_URL and hashlib.sha256(jar.read_bytes()).hexdigest() == CUSTOM_SHA256:
            return
        async with httpx.AsyncClient(follow_redirects=True, timeout=300) as client:
            response = await client.get(jar_url)
            response.raise_for_status()
            data = response.content
        if hashlib.sha256(data).hexdigest() != CUSTOM_SHA256:
            raise ValueError('Custom JAR checksum mismatch')
        # A direct jar is itself a ZIP; do not extract a nested jar from it.
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if 'META-INF/MANIFEST.MF' not in archive.namelist() or not any(
                name.startswith('com/unciv/') and name.endswith('.class') for name in archive.namelist()
            ):
                raise ValueError('Download is not an Unciv JAR')
        jar.parent.mkdir(parents=True, exist_ok=True)
        tmp = jar.with_suffix('.tmp')
        tmp.write_bytes(data)
        os.replace(tmp, jar)
        marker.write_text(CUSTOM_URL)

    async def _publish_mod(self, mod_dir: Path) -> None:
        (mod_dir / '.unciv-mod-ready').touch()
        await asyncio.to_thread(runtime(CUSTOM).sync_live_mod_snapshots)

    async def launch(self, config: dict) -> str:
        if not Path(self.jar_path).is_file():
            raise RuntimeError('Custom JAR unavailable; official fallback is prohibited')
        if hashlib.sha256(Path(self.jar_path).read_bytes()).hexdigest() != CUSTOM_SHA256:
            raise RuntimeError('Custom JAR checksum mismatch')
        return await super().launch(config)
