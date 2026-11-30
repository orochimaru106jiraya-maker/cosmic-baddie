"""Discord client, extension lifecycle, and gateway event logging."""

import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from utils.checks import UserError
from utils.ui import error_message, interaction_reply, respond

log = logging.getLogger(__name__)
EXTENSIONS = (
    "moderation",
    "autoroles",
    "roles",
    "tickets",
    "embeds",
    "permissions",
    "staff",
    "automation",
    "dashboard",
)


class CommandTree(app_commands.CommandTree):
    async def on_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        message = error_message(error)
        if message:
            try:
                await interaction_reply(interaction, message)
            except discord.HTTPException:
                log.info("Could not respond to interaction %s", interaction.id)


class CosmicBot(commands.Bot):
    def __init__(self, settings, db):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(
            command_prefix=settings.prefix,
            intents=intents,
            tree_cls=CommandTree,
            allowed_mentions=discord.AllowedMentions.none(),
            case_insensitive=True,
        )
        self.settings = settings
        self.db = db
        self.stopping = False
        self._was_ready = False
        self._effects: set[asyncio.Task] = set()
        self.add_check(self.accept_command)

    async def load_cogs(self) -> None:
        for extension in (f"cogs.{name}" for name in EXTENSIONS):
            if extension not in self.extensions:
                await self.load_extension(extension)

    async def setup_hook(self) -> None:
        await self.load_cogs()
        if self.settings.sync_commands:
            guild = (
                discord.Object(id=self.settings.guild_id)
                if self.settings.guild_id
                else None
            )
            if guild:
                self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            log.info(
                "Synced %s slash command groups to %s",
                len(synced),
                guild or "global scope",
            )

    async def accept_command(self, _ctx) -> bool:
        if not self.can_dispatch():
            raise UserError("The bot is shutting down. Try again after it restarts.")
        return True

    def can_dispatch(self) -> bool:
        if self.stopping:
            return False
        task = asyncio.current_task()
        if task and task not in self._effects:
            self._effects.add(task)
            task.add_done_callback(self._effects.discard)
        return True

    async def drain(self) -> None:
        self.stopping = True
        running = self._effects - {asyncio.current_task()}
        if running:
            _, pending = await asyncio.wait(running, timeout=8)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=2)

    async def on_command_error(
        self, ctx: commands.Context, error: commands.CommandError
    ) -> None:
        message = error_message(error)
        if message:
            try:
                await respond(ctx, message)
            except discord.HTTPException:
                log.info("Could not respond to command %s", ctx.command)

    async def on_connect(self) -> None:
        log.info("Discord gateway connected")

    async def on_ready(self) -> None:
        log.info(
            "Discord %s as %s in %s server(s)",
            "reconnected" if self._was_ready else "ready",
            self.user,
            len(self.guilds),
        )
        self._was_ready = True

    async def on_disconnect(self) -> None:
        if not self.stopping:
            log.warning(
                "Discord gateway disconnected. Automatic reconnection is enabled."
            )

    async def on_resumed(self) -> None:
        log.info("Discord gateway reconnected and resumed its session")

    async def on_error(self, event_method, *args, **kwargs) -> None:
        log.exception("Discord event %s failed", event_method)
