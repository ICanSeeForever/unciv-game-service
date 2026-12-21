"""Native publication of a FINAL validated save only; no generation here."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import tempfile


class CreationPublishError(RuntimeError):
    """Public-safe error; subprocess output is intentionally not exposed."""


async def run_private_process(*args: str, cwd: str, timeout: float = 180) -> str:
    proc = await asyncio.create_subprocess_exec(
        *args, cwd=cwd, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT)
    try:
        output, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise
    if proc.returncode:
        # Never put native stack traces/maps into ordinary task error/log fields.
        raise CreationPublishError("Native publication command failed")
    return output.decode("utf-8", errors="replace")


async def publish_final_game(jar_path: str, config: dict, final) -> str:
    """Use the selected native engine's auth and uploadGame(withPreview=true).

    This function MUST be called only after every final map/native check passes.
    The native publisher loads the validated final save and computes its preview;
    it cannot generate or upload intermediate candidates.
    """
    jar = Path(jar_path).resolve()
    source = Path(__file__).parents[1] / "game/native_engine/CreationPublisher.java"
    with tempfile.TemporaryDirectory(prefix="unciv-final-publish-") as directory:
        root = Path(directory)
        cfg = root / "config.json"
        save = root / "final.save"
        cfg.write_text(json.dumps(config), encoding="utf-8")
        save.write_text(final.save_text, encoding="utf-8")
        os.chmod(cfg, 0o600)
        os.chmod(save, 0o600)
        await run_private_process(
            "javac", "--release", "17", "-cp", str(jar), "-d", directory, str(source),
            cwd=str(jar.parent), timeout=90)
        output = await run_private_process(
            "java", "-cp", directory + os.pathsep + str(jar), "CreationPublisher",
            str(cfg), str(save), cwd=str(jar.parent), timeout=180)
        expected = "PUBLISHED_GAME_ID=" + final.game_id
        if expected not in output.splitlines():
            raise CreationPublishError("Native publication acknowledgment missing")
        return final.game_id
