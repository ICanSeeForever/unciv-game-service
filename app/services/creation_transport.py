"""Selected-engine transport for private staging; no legacy launcher changes."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import hashlib
from pathlib import Path
import shlex
import tempfile
import uuid

from app.config import settings
from app.services.creation_publish import (
    CreationPublishError, publish_final_game, run_private_process)


@asynccontextmanager
async def staging_engine(launcher):
    """Provide an isolated local engine copy for an SSH launcher, exact otherwise."""
    from app.launchers.ssh import SSHGameLauncher
    if not isinstance(launcher, SSHGameLauncher):
        from app.launchers.custom import CustomGameLauncher
        if isinstance(launcher, CustomGameLauncher):
            from app.game.engines import CUSTOM_SHA256
            def verified():
                with Path(launcher.jar_path).open("rb") as stream:
                    return hashlib.file_digest(stream, "sha256").hexdigest() == CUSTOM_SHA256
            if not await asyncio.to_thread(verified):
                raise CreationPublishError("Custom engine checksum mismatch")
        yield str(launcher.jar_path)
        return
    import asyncssh
    with tempfile.TemporaryDirectory(prefix="unciv-ssh-staging-") as directory:
        root = Path(directory)
        async with asyncssh.connect(**launcher._connect_kwargs()) as conn:
            async with asyncio.timeout(240):
                async with conn.start_sftp_client() as sftp:
                    await sftp.get(settings.ssh_unciv_jar_path, str(root / "Unciv.jar"))
                    mods = settings.ssh_unciv_work_dir.rstrip("/") + "/mods"
                    if await sftp.exists(mods):
                        await sftp.get(mods, str(root / "mods"), recurse=True)
        yield str(root / "Unciv.jar")


async def publish_staged(launcher, jar_path: str, config: dict, final) -> str:
    from app.launchers.ssh import SSHGameLauncher
    if not isinstance(launcher, SSHGameLauncher):
        return await publish_final_game(jar_path, config, final)
    # Preserve the remote launcher's network namespace, native authentication,
    # server URL and selected jar. Only FINAL checked save crosses this boundary.
    import asyncssh
    source = Path(__file__).parents[1] / "game/native_engine/CreationPublisher.java"
    remote_dir = "/tmp/unciv-final-publish-" + str(uuid.uuid4())
    quote = shlex.quote
    with tempfile.TemporaryDirectory(prefix="unciv-final-class-") as local_dir:
        await run_private_process(
            "javac", "--release", "17", "-cp", jar_path, "-d", local_dir,
            str(source), cwd=local_dir, timeout=90)
        async with asyncssh.connect(**launcher._connect_kwargs()) as conn:
            await conn.run("mkdir -m 700 " + quote(remote_dir), check=True)
            try:
                async with conn.start_sftp_client() as sftp:
                    await sftp.put(str(Path(local_dir) / "CreationPublisher.class"),
                                   remote_dir + "/CreationPublisher.class")
                    # Publish from the same immutable snapshot used to finalize.
                    # Never reload changed remote mods/JAR after map validation.
                    await sftp.put(jar_path, remote_dir + "/engine.jar")
                    for folder in ("jsons", "mods"):
                        local = Path(jar_path).parent / folder
                        if local.is_dir():
                            await sftp.put(str(local), remote_dir + "/" + folder, recurse=True)
                    for name, value in (("config.json", json.dumps(config)),
                                        ("final.save", final.save_text)):
                        async with sftp.open(remote_dir + "/" + name, "w") as stream:
                            await stream.write(value)
                        await sftp.chmod(remote_dir + "/" + name, 0o600)
                command = ("cd " + quote(remote_dir) + " && timeout --kill-after=5 180 java -cp "
                           + quote(remote_dir + ":" + remote_dir + "/engine.jar")
                           + " CreationPublisher " + quote(remote_dir + "/config.json")
                           + " " + quote(remote_dir + "/final.save"))
                try:
                    result = await conn.run(launcher._sudo(command), check=False, timeout=180)
                except (asyncio.TimeoutError, asyncssh.Error) as exc:
                    raise CreationPublishError("Remote native publication failed") from exc
                if result.exit_status or (
                    "PUBLISHED_GAME_ID=" + final.game_id not in (result.stdout or "").splitlines()
                ):
                    raise CreationPublishError("Remote native publication failed")
                return final.game_id
            finally:
                # The path is generated here, never supplied by a caller.
                await conn.run("rm -rf -- " + quote(remote_dir), check=False)
