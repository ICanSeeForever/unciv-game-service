from app.config import settings
from app.launchers.base import GameLauncher


def get_launcher(engine_variant: str = "official") -> GameLauncher:
    if engine_variant != "official":
        from app.game.engines import validate_variant
        validate_variant(engine_variant)
        from app.launchers.custom import CustomGameLauncher
        return CustomGameLauncher()
    if settings.launcher_type == "local":
        from app.launchers.local import LocalGameLauncher
        return LocalGameLauncher()
    elif settings.launcher_type == "ssh":
        from app.launchers.ssh import SSHGameLauncher
        return SSHGameLauncher()
    raise ValueError(f"Unknown LAUNCHER_TYPE: {settings.launcher_type!r}")
