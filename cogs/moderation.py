"""Moderation actions and scoped, confirmed message purges."""

import asyncio
import logging
import re
from datetime import datetime, timedelta

import discord
from discord.ext import commands

from utils.audit import audit, describe, publish
from utils.checks import UserError, audit_reason, require, require_target, snowflake
from utils.ui import card, confirm, respond, safe_text

log = logging.getLogger(__name__)
LINK = re.compile(
    r"(?:https?://|www\.|discord(?:app)?\.com/invite/|discord\.gg/)\S+", re.IGNORECASE
)
FLAGS = ("view_channel", "read_message_history", "manage_messages")


async def purge_messages(
    channel, amount: int, before, predicate
) -> tuple[int, int, bool]:
    """Scan at most amount recent messages. Return deleted, matched, and interrupted."""
    candidates = [
        msg
        async for msg in channel.history(limit=amount, before=before)
        if predicate(msg)
    ]
    cutoff = discord.utils.time_snowflake(
        discord.utils.utcnow() - timedelta(days=14) + timedelta(minutes=1), high=True
    )
    recent = [msg for msg in candidates if msg.id > cutoff]
    older = [msg for msg in candidates if msg.id <= cutoff]
    deleted = 0
    try:
        if len(recent) > 1:
            try:
                await channel.delete_messages(recent)
                deleted += len(recent)
                recent = []
            except discord.NotFound:
                pass  # A message may have been removed concurrently.
            except discord.HTTPException as error:
                if error.code != 50034:
                    raise
        for message in (*recent, *older):
            try:
                await message.delete()
                deleted += 1
            except discord.NotFound:
                pass
    except discord.HTTPException:
        log.exception("Message purge interrupted in channel %s", channel.id)
        return deleted, len(candidates), True
    return deleted, len(candidates), False


class Moderation(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._channel_locks = {}

    @commands.hybrid_command(description="Ban a server member after confirmation.")
    async def ban(
        self, ctx, member: discord.Member, *, reason: str = "No reason provided"
    ):
        await self._remove_member(ctx, member, reason, "ban", "ban_members")

    @commands.hybrid_command(description="Kick a server member after confirmation.")
    async def kick(
        self, ctx, member: discord.Member, *, reason: str = "No reason provided"
    ):
        await self._remove_member(ctx, member, reason, "kick", "kick_members")

    async def _remove_member(self, ctx, member, reason, action, permission):
        guild, actor, me = await require(
            ctx, (permission,), (permission,), scope="moderation"
        )
        require_target(actor, me, member)
        cancelled = await confirm(
            ctx, f"{action.capitalize()} {safe_text(str(member))} (ID {member.id})?"
        )
        if cancelled:
            return await respond(ctx, cancelled)
        guild, actor, me = await require(
            ctx, (permission,), (permission,), scope="moderation"
        )
        current = guild.get_member(member.id)
        if not current:
            raise UserError("This member is no longer in the server.")
        require_target(actor, me, current)
        if action == "ban":
            await guild.ban(
                current, reason=audit_reason(actor, reason), delete_message_seconds=0
            )
        else:
            await guild.kick(current, reason=audit_reason(actor, reason))
        await audit(self.bot.db, guild, "moderation", action, actor, current.id, reason)
        await respond(
            ctx, f"{action.capitalize()} completed for user ID `{current.id}`."
        )

    @commands.hybrid_command(description="Unban a user by their Discord ID.")
    async def unban(self, ctx, user_id: str, *, reason: str = "No reason provided"):
        guild, actor, _ = await require(
            ctx, ("ban_members",), ("ban_members",), scope="moderation"
        )
        target = snowflake(user_id)
        await ctx.defer(ephemeral=True)
        await guild.unban(discord.Object(id=target), reason=audit_reason(actor, reason))
        await audit(self.bot.db, guild, "moderation", "unban", actor, target, reason)
        await respond(ctx, f"Unbanned user ID `{target}`.")

    @commands.hybrid_command(description="Set a timeout of 1–40320 minutes.")
    async def timeout(
        self,
        ctx,
        member: discord.Member,
        minutes: commands.Range[int, 1, 40320],
        *,
        reason: str = "No reason provided",
    ):
        await self._timeout(ctx, member, minutes, reason)

    @commands.hybrid_command(description="Remove a member's timeout.")
    async def untimeout(
        self, ctx, member: discord.Member, *, reason: str = "No reason provided"
    ):
        await self._timeout(ctx, member, None, reason)

    async def _timeout(self, ctx, member, minutes, reason):
        guild, actor, me = await require(
            ctx, ("moderate_members",), ("moderate_members",), scope="moderation"
        )
        require_target(actor, me, member)
        if member.bot or member.guild_permissions.administrator:
            raise UserError(
                "Discord does not allow timeout actions on bots or administrators."
            )
        await ctx.defer(ephemeral=True)
        duration = timedelta(minutes=minutes) if minutes is not None else None
        await member.timeout(duration, reason=audit_reason(actor, reason))
        action = "timeout" if duration else "untimeout"
        detail = f"Duration: {minutes} minute(s)" if duration else ""
        await audit(
            self.bot.db, guild, "moderation", action, actor, member.id, reason, detail
        )
        await respond(
            ctx,
            f"Timed out user `{member.id}` for {minutes} minute(s)."
            if duration
            else f"Removed timeout for `{member.id}`.",
        )

    @commands.hybrid_command(description="Issue and record a warning.")
    async def warn(self, ctx, member: discord.Member, *, reason: str):
        guild, actor, me = await require(ctx, ("moderate_members",), scope="moderation")
        require_target(actor, me, member)
        async with self.bot.db.transaction() as conn:
            await conn.execute(
                "INSERT INTO warnings (guild_id, user_id, moderator_id, reason) VALUES (?, ?, ?, ?)",
                (guild.id, member.id, actor.id, reason),
            )
            await conn.execute(
                "INSERT INTO moderation_history (guild_id, action, actor_id, target_id, reason) VALUES (?, 'warn', ?, ?, ?)",
                (guild.id, actor.id, member.id, reason),
            )
        await respond(ctx, f"Warning recorded for user `{member.id}`.")
        await publish(
            self.bot.db,
            guild,
            "moderation",
            "Warning issued",
            describe(actor, member.id, reason),
        )

    @commands.hybrid_command(description="Show a member's latest warnings.")
    async def warnings(self, ctx, member: discord.Member):
        guild, _, _ = await require(ctx, ("moderate_members",), scope="moderation")
        rows = await self.bot.db.fetchall(
            "SELECT moderator_id, reason, created_at FROM warnings WHERE guild_id = ? AND user_id = ? ORDER BY id DESC LIMIT 10",
            (guild.id, member.id),
        )
        lines = [
            f"{discord.utils.format_dt(datetime.fromisoformat(row['created_at']), 'd')} · by `{row['moderator_id']}` · {safe_text(row['reason'], 220)}"
            for row in rows
        ]
        await respond(
            ctx,
            embed=card(
                f"Recent warnings for {safe_text(str(member), 120)}",
                "\n".join(lines) or "No warnings.",
            ),
        )

    @commands.hybrid_command(
        description="Clear active warnings and retain the moderation history."
    )
    async def clearwarnings(
        self, ctx, member: discord.Member, *, reason: str = "No reason provided"
    ):
        guild, actor, me = await require(ctx, ("moderate_members",), scope="moderation")
        require_target(actor, me, member)
        cancelled = await confirm(
            ctx, f"Clear all active warnings for user `{member.id}`?"
        )
        if cancelled:
            return await respond(ctx, cancelled)
        guild, actor, me = await require(ctx, ("moderate_members",), scope="moderation")
        current = guild.get_member(member.id)
        if not current:
            raise UserError("This member is no longer in the server.")
        require_target(actor, me, current)
        async with self.bot.db.transaction() as conn:
            async with conn.execute(
                "DELETE FROM warnings WHERE guild_id = ? AND user_id = ?",
                (guild.id, member.id),
            ) as cursor:
                count = cursor.rowcount
            await conn.execute(
                "INSERT INTO moderation_history (guild_id, action, actor_id, target_id, reason, details) "
                "VALUES (?, 'clear_warnings', ?, ?, ?, ?)",
                (guild.id, actor.id, member.id, reason, f"Cleared {count} warning(s)"),
            )
        await respond(ctx, f"Cleared {count} active warning(s).")
        await publish(
            self.bot.db,
            guild,
            "moderation",
            "Warnings cleared",
            describe(actor, member.id, reason, f"Cleared {count}"),
        )

    @commands.hybrid_command(
        description="Deny the @everyone Send Messages override in a text channel."
    )
    async def lock(self, ctx, channel: discord.TextChannel | None = None):
        await self._set_lock(ctx, channel, True)

    @commands.hybrid_command(
        description="Restore the @everyone override saved before a lock."
    )
    async def unlock(self, ctx, channel: discord.TextChannel | None = None):
        await self._set_lock(ctx, channel, False)

    async def _set_lock(self, ctx, channel, lock):
        channel = channel or ctx.channel
        if not isinstance(channel, discord.TextChannel):
            raise UserError("Select a server text channel.")
        guild, actor, _ = await require(
            ctx,
            ("manage_roles",),
            ("manage_roles",),
            channel=channel,
            scope="moderation",
        )
        await ctx.defer(ephemeral=True)
        guard = self._channel_locks.setdefault(channel.id, asyncio.Lock())
        async with guard:
            channel = guild.get_channel(channel.id) or channel
            db = self.bot.db
            keys = (guild.id, channel.id)
            saved = await db.fetchone(
                "SELECT previous FROM channel_locks WHERE guild_id = ? AND channel_id = ?",
                keys,
            )
            overwrite = channel.overwrites_for(guild.default_role)
            if lock:
                if not saved:
                    await db.execute(
                        "INSERT INTO channel_locks (guild_id, channel_id, previous) VALUES (?, ?, ?)",
                        (*keys, overwrite.send_messages),
                    )
                overwrite.send_messages = False
            else:
                if not saved:
                    raise UserError("There is no saved lock for this channel.")
                previous = saved["previous"]
                overwrite.send_messages = None if previous is None else bool(previous)
            await channel.set_permissions(
                guild.default_role,
                overwrite=None if overwrite.is_empty() else overwrite,
                reason=audit_reason(
                    actor, "Lock channel" if lock else "Restore channel override"
                ),
            )
            if not lock:
                await db.execute(
                    "DELETE FROM channel_locks WHERE guild_id = ? AND channel_id = ?",
                    keys,
                )
        await audit(
            db, guild, "moderation", "lock" if lock else "unlock", actor, channel.id
        )
        await respond(
            ctx,
            f"{'Set' if lock else 'Restored'} the @everyone Send Messages override in {channel.mention}.",
        )

    @commands.hybrid_command(
        description="Set a text channel's slowmode in seconds. Use 0 to turn it off."
    )
    async def slowmode(
        self,
        ctx,
        seconds: commands.Range[int, 0, 21600],
        channel: discord.TextChannel | None = None,
    ):
        channel = channel or ctx.channel
        if not isinstance(channel, discord.TextChannel):
            raise UserError("Select a server text channel.")
        guild, actor, _ = await require(
            ctx,
            ("manage_channels",),
            ("manage_channels",),
            channel=channel,
            scope="moderation",
        )
        await ctx.defer(ephemeral=True)
        await channel.edit(
            slowmode_delay=seconds, reason=audit_reason(actor, "Set slowmode")
        )
        await audit(
            self.bot.db,
            guild,
            "moderation",
            "slowmode",
            actor,
            channel.id,
            details=f"{seconds} seconds",
        )
        await respond(ctx, f"Slowmode in {channel.mention} is now {seconds} second(s).")

    @commands.hybrid_group(
        invoke_without_command=True,
        fallback="all",
        description="Confirm a purge of recent messages.",
    )
    async def purge(self, ctx, amount: commands.Range[int, 1, 100]):
        await self._purge(ctx, amount, "all", lambda _: True)

    @purge.command(
        name="user",
        description="Purge messages from one member within the recent scan.",
    )
    async def purge_user(
        self, ctx, amount: commands.Range[int, 1, 100], member: discord.Member
    ):
        await self._purge(
            ctx, amount, f"user {member.id}", lambda msg: msg.author.id == member.id
        )

    @purge.command(
        name="bots", description="Purge bot messages within the recent scan."
    )
    async def purge_bots(self, ctx, amount: commands.Range[int, 1, 100]):
        await self._purge(ctx, amount, "bots", lambda msg: msg.author.bot)

    @purge.command(
        name="links", description="Purge messages with links within the recent scan."
    )
    async def purge_links(self, ctx, amount: commands.Range[int, 1, 100]):
        await self._purge(
            ctx, amount, "links", lambda msg: LINK.search(msg.content) is not None
        )

    @purge.command(
        name="embeds",
        description="Purge messages containing embeds within the recent scan.",
    )
    async def purge_embeds(self, ctx, amount: commands.Range[int, 1, 100]):
        await self._purge(ctx, amount, "embeds", lambda msg: bool(msg.embeds))

    @purge.command(
        name="attachments",
        description="Purge messages with attachments within the recent scan.",
    )
    async def purge_attachments(self, ctx, amount: commands.Range[int, 1, 100]):
        await self._purge(ctx, amount, "attachments", lambda msg: bool(msg.attachments))

    async def _purge(self, ctx, amount, kind, predicate):
        channel = ctx.channel
        if not isinstance(channel, (discord.TextChannel, discord.Thread)):
            raise UserError("Use this command in a text channel or thread.")
        await require(ctx, FLAGS, FLAGS, channel=channel, scope="moderation")
        before = (
            ctx.message
            if ctx.interaction is None
            else discord.Object(id=ctx.interaction.id)
        )
        cancelled = await confirm(
            ctx,
            f"Delete matching messages ({kind}) from the {amount} messages immediately before this request?",
        )
        if cancelled:
            return await respond(ctx, cancelled)
        guild, actor, _ = await require(
            ctx, FLAGS, FLAGS, channel=channel, scope="moderation"
        )
        deleted, matched, interrupted = await purge_messages(
            channel, amount, before, predicate
        )
        await audit(
            self.bot.db,
            guild,
            "moderation",
            "purge",
            actor,
            channel.id,
            details=f"{kind}: deleted {deleted} of {matched} matches; scan {amount}; interrupted {interrupted}",
        )
        suffix = (
            " Discord interrupted the purge. Check the remaining messages before retrying."
            if interrupted
            else ""
        )
        await respond(
            ctx, f"Deleted {deleted} of {matched} matching message(s).{suffix}"
        )


async def setup(bot):
    await bot.add_cog(Moderation(bot))
