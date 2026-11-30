"""Administrative logging with separate routes and no message content capture."""

from typing import Literal

import discord
from discord.ext import commands

from utils.audit import CATEGORIES, publish, record
from utils.checks import UserError, require, require_permissions
from utils.ui import card, respond, safe_text

Category = Literal["moderation", "members", "messages", "roles", "channels", "tickets"]
LOG_PERMISSIONS = ("view_channel", "send_messages", "embed_links")


async def set_log_channel(db, guild, actor, category, channel):
    if category not in CATEGORIES:
        raise UserError(
            "Choose moderation, members, messages, roles, channels, or tickets."
        )
    if channel:
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            raise UserError("Select a text channel in this server.")
        require_permissions(guild.me, LOG_PERMISSIONS, channel)
        if await db.fetchone(
            "SELECT 1 FROM tickets WHERE guild_id=? AND channel_id=?",
            (guild.id, channel.id),
        ):
            raise UserError("Choose a staff log channel outside the ticket system.")
        await db.execute(
            "INSERT INTO logging_configuration VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, category) DO UPDATE SET channel_id=excluded.channel_id",
            (guild.id, category, channel.id),
        )
    else:
        await db.execute(
            "DELETE FROM logging_configuration WHERE guild_id=? AND category=?",
            (guild.id, category),
        )
    await record(
        db,
        guild.id,
        "logging_configuration_changed",
        actor.id,
        channel.id if channel else None,
        details=category,
    )


class Automation(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_group(
        invoke_without_command=True,
        fallback="status",
        description="Configure server automation and logs.",
    )
    async def automation(self, ctx):
        await self.show(ctx)

    @automation.command(
        name="setup",
        description="Set a channel for one category and enable administrative logging.",
    )
    async def setup_logs(self, ctx, category: Category, channel: discord.TextChannel):
        guild, actor, _ = await require(ctx, ("administrator",))
        await set_log_channel(self.bot.db, guild, actor, category, channel)
        await self.set_state(guild, actor, True)
        await respond(
            ctx,
            f"Administrative logging is enabled. `{category}` logs go to {channel.mention}.",
        )

    @automation.command(
        name="logs",
        description="Show logging routes or set or clear a category's channel.",
    )
    async def logs(
        self,
        ctx,
        category: Category | None = None,
        channel: discord.TextChannel | None = None,
        clear: bool = False,
    ):
        guild, actor, _ = await require(ctx, ("administrator",))
        if category is None or (channel is None and not clear):
            if clear or channel is not None:
                raise UserError("Choose a logging category for this change.")
            return await self.show(ctx)
        if clear and channel:
            raise UserError("Choose a channel or use `clear: true`.")
        await set_log_channel(self.bot.db, guild, actor, category, channel)
        await respond(
            ctx,
            f"`{category}` logs now go to {channel.mention}."
            if channel
            else f"Cleared the `{category}` logging route.",
        )

    @automation.command(
        name="enable",
        description="Enable sending administrative events to logging channels.",
    )
    async def enable(self, ctx):
        guild, actor, _ = await require(ctx, ("administrator",))
        await self.set_state(guild, actor, True)
        await respond(ctx, "Administrative event logging is enabled.")

    @automation.command(
        name="disable",
        description="Pause event posts while retaining routes and database history.",
    )
    async def disable(self, ctx):
        guild, actor, _ = await require(ctx, ("administrator",))
        await self.set_state(guild, actor, False)
        await respond(ctx, "Administrative event posts are paused.")

    async def set_state(self, guild, actor, enabled):
        await self.bot.db.execute(
            "INSERT INTO automation_settings VALUES (?, ?) ON CONFLICT(guild_id) DO UPDATE SET enabled=excluded.enabled",
            (guild.id, enabled),
        )
        await record(
            self.bot.db,
            guild.id,
            "automation_toggled",
            actor.id,
            details=f"Enabled: {enabled}",
        )

    async def show(self, ctx):
        guild, _, _ = await require(ctx, ("administrator",))
        embed = card("Administrative logging", await self.status_text(guild.id))
        await respond(ctx, embed=embed)

    async def status_text(self, guild_id):
        db = self.bot.db
        state = await db.fetchone(
            "SELECT enabled FROM automation_settings WHERE guild_id=?", (guild_id,)
        )
        rows = await db.fetchall(
            "SELECT category, channel_id FROM logging_configuration WHERE guild_id=?",
            (guild_id,),
        )
        routes = {row["category"]: f"<#{row['channel_id']}>" for row in rows}
        labels = [
            f"**{category.capitalize()}** {routes.get(category, 'Unconfigured')}"
            for category in CATEGORIES
        ]
        enabled = "Enabled" if state is None or state[0] else "Paused"
        return f"**Status** {enabled}\n" + "\n".join(labels)

    async def event(self, guild, category, title, detail):
        if self.bot.can_dispatch():
            await publish(self.bot.db, guild, category, title, detail)

    @commands.Cog.listener()
    async def on_member_join(self, member):
        await self.event(
            member.guild,
            "members",
            "Member joined",
            f"User `{member.id}` · {safe_text(str(member), 100)}",
        )

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        await self.event(
            member.guild,
            "members",
            "Member left",
            f"User `{member.id}` · {safe_text(str(member), 100)}",
        )

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        added = set(after.roles) - set(before.roles)
        removed = set(before.roles) - set(after.roles)
        if added or removed:
            added_ids = (
                ", ".join(f"`{role.id}`" for role in sorted(added)[:20]) or "None"
            )
            removed_ids = (
                ", ".join(f"`{role.id}`" for role in sorted(removed)[:20]) or "None"
            )
            await self.event(
                after.guild,
                "roles",
                "Member roles changed",
                f"User `{after.id}`\nAdded {added_ids}\nRemoved {removed_ids}",
            )

    async def message_event(self, payload, title, detail):
        if not payload.guild_id or not self.bot.can_dispatch():
            return
        guild = self.bot.get_guild(payload.guild_id)
        if not guild:
            return
        channel = guild.get_channel_or_thread(payload.channel_id)
        parent = (
            channel.parent_id
            if isinstance(channel, discord.Thread)
            else payload.channel_id
        )
        if await self.bot.db.fetchone(
            "SELECT 1 FROM tickets WHERE guild_id=? AND channel_id IN (?, ?)",
            (guild.id, payload.channel_id, parent),
        ):
            return
        await publish(
            self.bot.db,
            guild,
            "messages",
            title,
            f"Channel `{payload.channel_id}`\n{detail}",
        )

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        actor = (
            f" · Author `{payload.cached_message.author.id}`"
            if payload.cached_message
            else ""
        )
        await self.message_event(
            payload, "Message deleted", f"Message `{payload.message_id}`{actor}"
        )

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        await self.message_event(
            payload,
            "Messages deleted in bulk",
            f"Messages removed · {len(payload.message_ids)}",
        )

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        content = payload.data.get("content")
        if "edited_timestamp" in payload.data and content is not None:
            if payload.cached_message and payload.cached_message.content == content:
                return
            await self.message_event(
                payload, "Message edited", f"Message `{payload.message_id}`"
            )

    @commands.Cog.listener()
    async def on_guild_role_create(self, role):
        await self.event(
            role.guild,
            "roles",
            "Role created",
            f"Role `{role.id}` · {safe_text(role.name, 100)}",
        )

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role):
        await self.event(
            role.guild,
            "roles",
            "Role deleted",
            f"Role `{role.id}` · {safe_text(role.name, 100)}",
        )

    @commands.Cog.listener()
    async def on_guild_role_update(self, before, after):
        if before.permissions != after.permissions:
            changes = [
                f"{'+' if enabled else '−'} `{flag}`"
                for flag, enabled in after.permissions
                if getattr(before.permissions, flag) != enabled
            ]
            await self.event(
                after.guild,
                "roles",
                "Role permissions changed",
                f"Role `{after.id}` · {safe_text(after.name, 100)}\n"
                + "\n".join(changes),
            )

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        await self.event(
            channel.guild, "channels", "Channel created", f"Channel `{channel.id}`"
        )

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        await self.event(
            channel.guild, "channels", "Channel deleted", f"Channel `{channel.id}`"
        )

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before, after):
        old, new = before.overwrites, after.overwrites
        if old != new:
            changed = sorted(
                target.id
                for target in old.keys() | new.keys()
                if old.get(target) != new.get(target)
            )
            await self.event(
                after.guild,
                "channels",
                "Channel permissions changed",
                f"Channel `{after.id}`\nUpdated overrides for "
                + ", ".join(f"`{id_}`" for id_ in changed[:30]),
            )


async def setup(bot):
    await bot.add_cog(Automation(bot))
