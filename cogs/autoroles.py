"""Default join roles with deny-by-default configuration."""

import logging

import discord
from discord.ext import commands

from utils.audit import audit
from utils.checks import (
    SENSITIVE_PERMISSIONS,
    UserError,
    audit_reason,
    require,
    require_role,
)
from utils.ui import card, respond

log = logging.getLogger(__name__)
STAFF_ROLE_QUERY = (
    "SELECT role_id FROM staff_configuration WHERE guild_id = ? AND role_id = ? "
    "UNION ALL SELECT staff_role_id FROM ticket_settings WHERE guild_id = ? AND staff_role_id = ? "
    "UNION ALL SELECT staff_role_id FROM tickets WHERE guild_id = ? AND staff_role_id = ? AND status != 'deleted' LIMIT 1"
)


async def is_staff_role(db, guild_id, role_id):
    return await db.fetchone(
        STAFF_ROLE_QUERY,
        (guild_id, role_id) * 3,
    )


def safe_default_role(role):
    return (
        not role.is_default()
        and not role.managed
        and not (role.permissions & SENSITIVE_PERMISSIONS).value
    )


class AutoRoles(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_group(
        invoke_without_command=True,
        fallback="status",
        description="Configure default join roles.",
    )
    async def autorole(self, ctx):
        await self._list(ctx)

    @autorole.command(
        name="set", description="Add one safe default role. Repeat to add more."
    )
    async def set(self, ctx, role: discord.Role):
        guild, actor, me = await require(ctx, ("manage_roles",), ("manage_roles",))
        require_role(actor, me, role)
        if not safe_default_role(role):
            raise UserError(
                "Choose a default role without moderation, management, or ticket staff access."
            )
        db = self.bot.db
        async with db.transaction() as conn:
            async with conn.execute(
                STAFF_ROLE_QUERY, (guild.id, role.id) * 3
            ) as cursor:
                if await cursor.fetchone():
                    raise UserError("A staff role cannot also be a default join role.")
            async with conn.execute(
                "INSERT OR IGNORE INTO auto_roles VALUES (?, ?)", (guild.id, role.id)
            ) as cursor:
                added = cursor.rowcount
        await respond(
            ctx,
            f"{role.mention} {'was added' if added else 'is already configured'} as a default role. Use `autorole toggle` to enable assignment.",
        )
        if added:
            await audit(self.bot.db, guild, "roles", "autorole_added", actor, role.id)

    @autorole.command(
        name="remove", description="Remove a role from the default role list."
    )
    async def remove(self, ctx, role: discord.Role):
        guild, actor, _ = await require(ctx, ("manage_roles",))
        if not await self.bot.db.execute(
            "DELETE FROM auto_roles WHERE guild_id = ? AND role_id = ?",
            (guild.id, role.id),
        ):
            raise UserError("This role is not configured as a default.")
        await respond(ctx, f"Removed {role.mention} from default assignment.")
        await audit(self.bot.db, guild, "roles", "autorole_removed", actor, role.id)

    @autorole.command(
        name="list", description="Show auto-role status and configured default roles."
    )
    async def list_roles(self, ctx):
        await self._list(ctx)

    async def _list(self, ctx):
        guild, _, _ = await require(ctx, ("manage_roles",))
        db = self.bot.db
        enabled = await db.fetchone(
            "SELECT enabled FROM autorole_settings WHERE guild_id = ?", (guild.id,)
        )
        rows = await db.fetchall(
            "SELECT role_id FROM auto_roles WHERE guild_id = ? ORDER BY role_id LIMIT 50",
            (guild.id,),
        )
        roles = (
            "\n".join(f"<@&{row['role_id']}>" for row in rows)
            or "No default roles are configured."
        )
        await respond(
            ctx,
            embed=card(
                "Default join roles",
                f"**Status** {'Enabled' if enabled and enabled[0] else 'Disabled'}\n{roles}",
            ),
        )

    @autorole.command(
        name="toggle", description="Enable or disable default role assignment."
    )
    async def toggle(self, ctx, enabled: bool):
        guild, actor, _ = await require(
            ctx, ("manage_roles",), ("manage_roles",) if enabled else ()
        )
        await self.bot.db.execute(
            "INSERT INTO autorole_settings VALUES (?, ?) ON CONFLICT(guild_id) DO UPDATE SET enabled=excluded.enabled",
            (guild.id, enabled),
        )
        await respond(
            ctx, f"Default assignment {'enabled' if enabled else 'disabled'}."
        )
        await audit(
            self.bot.db,
            guild,
            "roles",
            "autorole_toggled",
            actor,
            details=f"Enabled: {enabled}",
        )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot or not self.bot.can_dispatch():
            return
        guild = member.guild
        db = self.bot.db
        me = guild.me
        if me is None or not me.guild_permissions.manage_roles:
            return
        rows = await db.fetchall(
            "SELECT r.role_id FROM auto_roles r JOIN autorole_settings s USING (guild_id) WHERE r.guild_id = ? AND s.enabled = 1",
            (guild.id,),
        )
        for row in rows:
            role = guild.get_role(row["role_id"])
            if (
                role is None
                or role >= me.top_role
                or not safe_default_role(role)
                or await is_staff_role(db, guild.id, row["role_id"])
            ):
                log.warning(
                    "Skipped unavailable or privileged default role %s in server %s",
                    row["role_id"],
                    guild.id,
                )
                continue
            try:
                await member.add_roles(
                    role, reason=audit_reason(me, "Default join role")
                )
            except discord.HTTPException:
                log.warning(
                    "Could not assign default role %s in server %s",
                    role.id,
                    guild.id,
                    exc_info=True,
                )


async def setup(bot):
    await bot.add_cog(AutoRoles(bot))
