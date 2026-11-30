"""Project-relative paths and environment configuration shared by both hosts."""

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

from hosting import ConfigurationError, Hosting, env_bool

ROOT = Path(__file__).resolve().parent


def load_environment() -> None:
    load_dotenv(ROOT / ".env", override=False, interpolate=False)


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    hosting: Hosting
    database_path: Path
    require_existing: bool
    prefix: str
    timezone: ZoneInfo
    sync_commands: bool
    guild_id: int | None
    maintenance: bool

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ
        token = env.get("DISCORD_TOKEN", "").strip()
        maintenance = env_bool(env, "DATABASE_MAINTENANCE")
        if not token and not maintenance:
            raise ConfigurationError("Set DISCORD_TOKEN before starting the bot.")
        hosting = Hosting.from_env(env)
        prefix = env.get("COMMAND_PREFIX", "!").strip()
        if not 1 <= len(prefix) <= 10 or any(char.isspace() for char in prefix):
            raise ConfigurationError(
                "COMMAND_PREFIX must contain 1–10 non-whitespace characters."
            )
        try:
            timezone = ZoneInfo(env.get("BOT_TIMEZONE", "Asia/Kolkata").strip())
        except (ValueError, ZoneInfoNotFoundError) as error:
            raise ConfigurationError(
                "BOT_TIMEZONE must be an IANA timezone such as Asia/Kolkata."
            ) from error
        guild = env.get("DISCORD_GUILD_ID", "").strip()
        if guild and (
            not guild.isdecimal() or len(guild) > 20 or not 0 < int(guild) < 2**64
        ):
            raise ConfigurationError(
                "DISCORD_GUILD_ID must be a valid Discord server ID."
            )
        return cls(
            token,
            hosting,
            hosting.database_path(ROOT, env),
            env_bool(env, "DATABASE_REQUIRE_EXISTING"),
            prefix,
            timezone,
            env_bool(env, "SYNC_COMMANDS", True),
            int(guild) if guild else None,
            maintenance,
        )


def configure_logging() -> None:
    level = os.environ.get("LOG_LEVEL", "INFO").strip().upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ConfigurationError(
            "LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL."
        )
    logging.basicConfig(
        level=level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    logging.getLogger("discord.http").setLevel(logging.INFO)
    logging.getLogger("discord.webhook").setLevel(logging.INFO)
