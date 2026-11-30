"""Shared Discord responses, error handling, and confirmation views."""

import logging
import sqlite3

import discord
from discord import app_commands
from discord.ext import commands

from database.manager import DatabaseError
from utils.checks import UserError

log = logging.getLogger(__name__)
FOOTER = "Cosmic ki baddie"


def card(title: str, description: str = "", *, timestamp=False) -> discord.Embed:
    embed = discord.Embed(
        title=title,
        description=description or None,
        color=0x8B5CF6,
        timestamp=discord.utils.utcnow() if timestamp else None,
    )
    embed.set_footer(text=FOOTER)
    return embed


async def respond(ctx, message: str | None = None, **kwargs):
    return await ctx.send(
        message,
        ephemeral=ctx.interaction is not None,
        allowed_mentions=discord.AllowedMentions.none(),
        **kwargs,
    )


def safe_text(value: str, length: int = 500) -> str:
    return discord.utils.escape_markdown(discord.utils.escape_mentions(value))[:length]


async def interaction_reply(interaction: discord.Interaction, message: str, **kwargs):
    send = (
        interaction.followup.send
        if interaction.response.is_done()
        else interaction.response.send_message
    )
    await send(
        message,
        ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none(),
        **kwargs,
    )


def error_message(error: Exception) -> str | None:
    while isinstance(
        error,
        (
            commands.CommandInvokeError,
            app_commands.CommandInvokeError,
            commands.HybridCommandError,
        ),
    ):
        error = error.original
    if isinstance(error, UserError):
        return str(error)
    if isinstance(error, commands.CommandNotFound):
        return None
    if isinstance(error, (commands.NoPrivateMessage, app_commands.NoPrivateMessage)):
        return "Use this command in a server."
    if isinstance(
        error, (commands.MissingPermissions, app_commands.MissingPermissions)
    ):
        return "You are missing a required permission."
    if isinstance(
        error,
        (
            commands.BotMissingPermissions,
            app_commands.BotMissingPermissions,
            discord.Forbidden,
        ),
    ):
        return "Discord denied access. Check my permissions, channel overrides, and role position."
    if isinstance(error, commands.MissingRequiredArgument):
        return f"Provide a value for `{error.param.name}`."
    if isinstance(error, (commands.UserInputError, app_commands.TransformerError)):
        return (
            "One or more arguments are invalid. Check the command usage and try again."
        )
    if isinstance(error, (commands.CheckFailure, app_commands.CheckFailure)):
        return "You are not authorized to use this command here."
    if isinstance(error, discord.NotFound):
        if error.code in {10062, 10015}:
            log.info("Discord interaction expired: %s", error.code)
            return "That interaction expired. Run the command again."
        return "Discord could not find the requested member, message, channel, or role."
    log.error(
        "Command or interaction failed",
        exc_info=(type(error), error, error.__traceback__),
    )
    if isinstance(error, (DatabaseError, sqlite3.Error)):
        return "The database could not complete this request. Check the bot logs before retrying."
    if isinstance(error, discord.HTTPException):
        return (
            "Discord could not complete this request. Check the result before retrying."
        )
    return "This request failed. The bot logs contain more information."


class SafeView(discord.ui.View):
    async def on_error(
        self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item
    ) -> None:
        message = error_message(error)
        if message:
            try:
                await interaction_reply(interaction, message)
            except discord.HTTPException:
                log.info("Could not respond to interaction %s", interaction.id)


class Confirm(SafeView):
    def __init__(self, actor_id: int):
        super().__init__(timeout=35)
        self.actor_id = actor_id
        self.confirmed = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.actor_id:
            return True
        await interaction_reply(
            interaction, "Only the person who requested this action can confirm it."
        )
        return False

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger)
    async def approve(self, interaction: discord.Interaction, _):
        if self.is_finished():
            await interaction_reply(
                interaction, "This request has already been answered."
            )
            return
        self.confirmed = True
        self.stop()
        await interaction.response.defer()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def reject(self, interaction: discord.Interaction, _):
        if self.is_finished():
            await interaction_reply(
                interaction, "This request has already been answered."
            )
            return
        self.stop()
        await interaction.response.defer()


async def confirm(ctx, description: str) -> str | None:
    view = Confirm(ctx.author.id)
    message = await respond(ctx, description, view=view)
    timed_out = await view.wait()
    try:
        await message.edit(view=None)
    except discord.HTTPException:
        pass
    if timed_out:
        return "Confirmation expired. Run the command again."
    if not view.confirmed:
        return "Action cancelled."
    return None
