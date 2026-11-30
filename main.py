"""Run the same Discord worker on either host."""

import asyncio
import logging
import os
import signal
import sqlite3

import aiohttp
import discord

from bot import CosmicBot
from config import Settings, configure_logging, load_environment
from database.maintenance import instance_lock
from database.manager import Database, DatabaseError
from hosting import ConfigurationError

log = logging.getLogger(__name__)


async def connect(bot: CosmicBot, token: str) -> None:
    delay = 2
    while True:
        try:
            await bot.login(token)
        except (
            aiohttp.ClientConnectionError,
            discord.DiscordServerError,
            TimeoutError,
        ) as error:
            log.warning(
                "Discord startup connection failed (%s). Retrying in %s seconds.",
                type(error).__name__,
                delay,
            )
            await bot.http.close()
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
        else:
            break
    await bot.connect(reconnect=True)


async def supervise(bot: CosmicBot, token: str, stop: asyncio.Event) -> None:
    async with bot:
        gateway = asyncio.create_task(connect(bot, token), name="discord-gateway")
        shutdown = asyncio.create_task(stop.wait(), name="shutdown-signal")
        try:
            done, _ = await asyncio.wait(
                {gateway, shutdown}, return_when=asyncio.FIRST_COMPLETED
            )
            if gateway in done:
                await gateway
                if not stop.is_set():
                    raise RuntimeError("Discord gateway exited unexpectedly.")
        finally:
            if stop.is_set():
                log.info("Shutdown requested. Draining Discord operations.")
            await bot.drain()
            shutdown.cancel()
            if not gateway.done():
                gateway.cancel()
            await asyncio.gather(gateway, shutdown, return_exceptions=True)


async def run(settings: Settings) -> None:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    signals = []
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop.set)
            signals.append(signum)
        except NotImplementedError:
            previous = signal.signal(
                signum, lambda *_: loop.call_soon_threadsafe(stop.set)
            )
            signals.append((signum, previous))
    log.info(
        "Starting Cosmic ki baddie on %s using %s",
        settings.hosting.platform,
        settings.database_path,
    )
    try:
        settings.hosting.check_storage(settings.database_path)
        if settings.maintenance:
            log.info("Database maintenance mode enabled. Discord login disabled.")
            await stop.wait()
        else:
            with instance_lock(settings.database_path):
                async with Database(
                    settings.database_path, settings.require_existing
                ) as db:
                    if not stop.is_set():
                        await supervise(CosmicBot(settings, db), settings.token, stop)
    finally:
        for binding in signals:
            if isinstance(binding, tuple):
                signal.signal(*binding)
            else:
                loop.remove_signal_handler(binding)
        log.info("Cosmic ki baddie shutdown complete")


def main() -> int:
    os.umask(0o077)
    load_environment()
    try:
        configure_logging()
        asyncio.run(run(Settings.from_env()))
    except (ConfigurationError, DatabaseError, sqlite3.Error, OSError) as error:
        log.error("%s", error)
        return 1
    except discord.LoginFailure:
        log.error("Discord rejected DISCORD_TOKEN. Check the saved bot token.")
        return 1
    except discord.PrivilegedIntentsRequired:
        log.error(
            "Enable Server Members Intent and Message Content Intent in the Discord Developer Portal."
        )
        return 1
    except KeyboardInterrupt:
        return 0
    except Exception:
        log.exception("Cosmic ki baddie stopped unexpectedly")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
