"""Configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Config:
    token: str = field(repr=False)  # never printed or logged
    database_path: Path
    guild_id: int | None = None
    unverified_can_see: bool = True
    log_level: str = "INFO"


def load_config(env: dict[str, str] | None = None) -> Config:
    env = dict(os.environ) if env is None else env

    def get(name: str) -> str:
        return env.get(name, "").strip()

    token = get("DISCORD_TOKEN")
    if not token:
        raise ConfigError("DISCORD_TOKEN is not set. Copy .env.example to .env and fill it in.")

    guild_id = get("GUILD_ID")
    if guild_id and not guild_id.isdigit():
        raise ConfigError("GUILD_ID must be a number (your server ID).")

    if get("DATABASE_PATH"):
        database_path = Path(get("DATABASE_PATH"))
    elif get("RAILWAY_VOLUME_MOUNT_PATH"):
        database_path = Path(get("RAILWAY_VOLUME_MOUNT_PATH")) / "verification.db"
    else:
        database_path = Path("data/verification.db")

    return Config(
        token=token,
        database_path=database_path,
        guild_id=int(guild_id) if guild_id else None,
        unverified_can_see=get("UNVERIFIED_CAN_SEE_VERIFICATION").lower() not in {"false", "0", "no"},
        log_level=get("LOG_LEVEL").upper() or "INFO",
    )
