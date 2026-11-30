"""Persistent staff history and configurable Discord log routing."""

import logging

import discord

from utils.ui import card, safe_text

log = logging.getLogger(__name__)
CATEGORIES = ("moderation", "members", "messages", "roles", "channels", "tickets")


async def record(db, guild_id, action, actor_id, target_id=None, reason="", details=""):
    await db.execute(
        "INSERT INTO moderation_history (guild_id, action, actor_id, target_id, reason, details) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (guild_id, action, actor_id, target_id, reason, details),
    )


async def publish(db, guild, category, title, description):
    state = await db.fetchone(
        "SELECT enabled FROM automation_settings WHERE guild_id = ?", (guild.id,)
    )
    if state and not state["enabled"]:
        return
    row = await db.fetchone(
        "SELECT channel_id FROM logging_configuration WHERE guild_id = ? AND category = ?",
        (guild.id, category),
    )
    if row is None:
        return
    channel = guild.get_channel(row["channel_id"])
    if not isinstance(channel, discord.TextChannel) or guild.me is None:
        log.warning(
            "Logging channel %s is missing or unavailable in server %s",
            row["channel_id"],
            guild.id,
        )
        return
    perms = channel.permissions_for(guild.me)
    if not (perms.view_channel and perms.send_messages and perms.embed_links):
        log.warning(
            "Missing permissions for logging channel %s in server %s",
            channel.id,
            guild.id,
        )
        return
    try:
        await channel.send(
            embed=card(title, description[:4000], timestamp=True),
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.HTTPException:
        log.warning(
            "Could not post %s log in server %s", category, guild.id, exc_info=True
        )


async def audit(db, guild, category, action, actor, target=None, reason="", details=""):
    await record(db, guild.id, action, actor.id, target, reason, details)
    await publish(
        db,
        guild,
        category,
        action.replace("_", " ").capitalize(),
        describe(actor, target, reason, details),
    )


def describe(actor, target=None, reason="", details="") -> str:
    lines = [f"Actor ID `{actor.id}`"]
    if target is not None:
        lines.append(f"Target ID `{target}`")
    if reason:
        lines.append(f"**Reason** {safe_text(reason)}")
    if details:
        lines.append(safe_text(details))
    return "\n".join(lines)
