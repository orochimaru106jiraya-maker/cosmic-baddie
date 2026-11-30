"""Discord authorization shared by prefix commands, slash commands, and views."""

import discord
from discord.ext import commands


class UserError(commands.CommandError):
    pass


CAPABILITIES = ("moderation", "tickets", "embeds", "roles")
SENSITIVE_FLAGS = frozenset(
    {
        "administrator",
        "manage_guild",
        "manage_roles",
        "manage_channels",
        "manage_webhooks",
        "ban_members",
        "kick_members",
        "manage_messages",
        "mention_everyone",
        "moderate_members",
        "manage_threads",
        "manage_guild_expressions",
        "manage_events",
        "mute_members",
        "deafen_members",
        "move_members",
        "manage_nicknames",
        "view_audit_log",
        "view_guild_insights",
        "pin_messages",
        "bypass_slowmode",
        "manage_permissions",
        "manage_emojis",
        "manage_emojis_and_stickers",
        "manage_expressions",
    }
)
SENSITIVE_PERMISSIONS = discord.Permissions(
    **{
        name: True
        for name in SENSITIVE_FLAGS
        if name in discord.Permissions.VALID_FLAGS
    }
)


def member_context(ctx: commands.Context) -> tuple[discord.Guild, discord.Member]:
    if ctx.guild is None or not isinstance(ctx.author, discord.Member):
        raise UserError("Use this command in a server.")
    return ctx.guild, ctx.guild.get_member(ctx.author.id) or ctx.author


def require_permissions(
    member: discord.Member, permissions: tuple[str, ...], channel=None
) -> None:
    current = channel.permissions_for(member) if channel else member.guild_permissions
    missing = [
        name.replace("_", " ").title()
        for name in permissions
        if not getattr(current, name)
    ]
    if missing:
        subject = (
            "I need"
            if member.guild.me and member.id == member.guild.me.id
            else "You need"
        )
        raise UserError(f"{subject} {', '.join(missing)} here.")


async def has_scope(db, member: discord.Member, scope: str) -> bool:
    if member.guild_permissions.administrator:
        return True
    setting = await db.fetchone(
        "SELECT staff_restricted FROM guild_settings WHERE guild_id = ?",
        (member.guild.id,),
    )
    if not setting or not setting["staff_restricted"]:
        return True
    rows = await db.fetchall(
        "SELECT role_id, capabilities FROM staff_configuration WHERE guild_id = ?",
        (member.guild.id,),
    )
    roles = {role.id for role in member.roles}
    return any(
        row["role_id"] in roles and scope in row["capabilities"].split(",")
        for row in rows
    )


async def require(ctx, actor=(), bot=(), *, channel=None, scope=None):
    guild, member = member_context(ctx)
    me = guild.me
    if me is None:
        raise UserError("My server membership is unavailable. Try again shortly.")
    require_permissions(member, actor, channel)
    require_permissions(me, bot, channel)
    if scope and not await has_scope(ctx.bot.db, member, scope):
        raise UserError(
            "A server administrator must enable this capability for one of your staff roles."
        )
    return guild, member, me


def require_target(
    actor: discord.Member, me: discord.Member, target: discord.Member
) -> None:
    if target.id in {actor.id, me.id, target.guild.owner_id}:
        raise UserError("This action cannot target you, me, or the server owner.")
    if actor.id != target.guild.owner_id and target.top_role >= actor.top_role:
        raise UserError("Your highest role must be above the member's highest role.")
    if target.top_role >= me.top_role:
        raise UserError("My highest role must be above the member's highest role.")


def require_role(
    actor: discord.Member, me: discord.Member, role: discord.Role, *, check_grants=True
) -> None:
    if role.is_default() or role.managed:
        raise UserError(
            "Choose a role other than @everyone or an integration-managed role."
        )
    if actor.id != actor.guild.owner_id and role >= actor.top_role:
        raise UserError("Your highest role must be above the selected role.")
    if role >= me.top_role:
        raise UserError("My highest role must be above the selected role.")
    if check_grants:
        require_grantable(actor, me, role.permissions)


def require_grantable(
    actor: discord.Member, me: discord.Member, permissions: discord.Permissions
) -> None:
    if actor.id != actor.guild.owner_id and not permissions.is_subset(
        actor.guild_permissions
    ):
        raise UserError("You can only manage grants for permissions you already have.")
    if not permissions.is_subset(me.guild_permissions):
        raise UserError("I can only manage grants for permissions I already have.")


def audit_reason(actor: discord.Member, reason: str) -> str:
    return f"Cosmic ki baddie | moderator {actor.id} | {reason}"[:512]


def snowflake(value: str) -> int:
    if not value.isdecimal() or len(value) > 20 or not 0 < int(value) < 2**63:
        raise UserError("Enter a valid numeric Discord ID.")
    return int(value)
