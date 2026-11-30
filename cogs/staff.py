"""Staff capabilities layered on top of Discord permissions and hierarchy."""

from datetime import datetime
from typing import Literal

import discord
from discord.ext import commands

from utils.audit import audit
from utils.checks import CAPABILITIES, UserError, require, require_role, snowflake
from utils.ui import card, respond, safe_text

Scope = Literal["moderation", "tickets", "embeds", "roles"]


class Staff(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_group(description="Manage staff roles and review staff activity.")
    async def staff(self, ctx):
        await respond(
            ctx,
            "Use `staff list` to see configured capabilities or `staff history` to review activity.",
        )

    @staff.command(
        name="setup",
        description="Require configured staff scopes as well as Discord permissions.",
    )
    async def staff_setup(self, ctx, restricted: bool):
        guild, actor, _ = await require(ctx, ("administrator",))
        await self.bot.db.execute(
            "INSERT INTO guild_settings (guild_id, staff_restricted) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET staff_restricted=excluded.staff_restricted",
            (guild.id, restricted),
        )
        await audit(
            self.bot.db,
            guild,
            "moderation",
            "staff_restriction_changed",
            actor,
            details=f"Enabled: {restricted}",
        )
        await respond(
            ctx,
            f"Staff capability restrictions {'enabled' if restricted else 'disabled'}. Discord permissions and hierarchy still apply.",
        )

    @staff.command(name="add", description="Register a role for staff capabilities.")
    async def add(self, ctx, role: discord.Role):
        guild, actor, me = await require(ctx, ("administrator",))
        require_role(actor, me, role, check_grants=False)
        db = self.bot.db
        async with db.transaction() as conn:
            async with conn.execute(
                "SELECT 1 FROM auto_roles WHERE guild_id=? AND role_id=?",
                (guild.id, role.id),
            ) as cursor:
                if await cursor.fetchone():
                    raise UserError(
                        "Remove this role from default join roles before registering it as staff."
                    )
            async with conn.execute(
                "INSERT OR IGNORE INTO staff_configuration VALUES (?, ?, '')",
                (guild.id, role.id),
            ) as cursor:
                if not cursor.rowcount:
                    raise UserError("This role is already registered as a staff role.")
        await audit(db, guild, "moderation", "staff_role_added", actor, role.id)
        await respond(
            ctx,
            f"Registered {role.mention}. Use `staff permissions` to allow specific capabilities.",
        )

    @staff.command(
        name="remove",
        description="Remove a registered staff role and its bot capabilities.",
    )
    async def remove(self, ctx, role: discord.Role):
        guild, actor, _ = await require(ctx, ("administrator",))
        if not await self.bot.db.execute(
            "DELETE FROM staff_configuration WHERE guild_id=? AND role_id=?",
            (guild.id, role.id),
        ):
            raise UserError("This role is not registered as staff.")
        await audit(
            self.bot.db, guild, "moderation", "staff_role_removed", actor, role.id
        )
        await respond(ctx, f"Removed {role.mention} from the staff configuration.")

    @staff.command(
        name="list", description="List staff roles and their allowed command areas."
    )
    async def list_roles(self, ctx, page: commands.Range[int, 1, 20] = 1):
        guild, _, _ = await require(ctx, ("administrator",))
        rows = await self.bot.db.fetchall(
            "SELECT role_id, capabilities FROM staff_configuration WHERE guild_id=? ORDER BY role_id LIMIT 20 OFFSET ?",
            (guild.id, (page - 1) * 20),
        )
        state = await self.bot.db.fetchone(
            "SELECT staff_restricted FROM guild_settings WHERE guild_id=?", (guild.id,)
        )
        lines = [
            f"<@&{row['role_id']}> · {row['capabilities'].replace(',', ', ') or 'No capabilities'}"
            for row in rows
        ]
        mode = "Enabled" if state and state[0] else "Disabled"
        await respond(
            ctx,
            embed=card(
                f"Staff roles · page {page}",
                f"**Capability restrictions** {mode}\n"
                + ("\n".join(lines) or "No entries on this page."),
            ),
        )

    @staff.command(
        name="permissions",
        description="Enable or disable a bot capability for a staff role.",
    )
    async def permissions(
        self, ctx, role: discord.Role, capability: Scope, enabled: bool
    ):
        guild, actor, me = await require(ctx, ("administrator",))
        require_role(actor, me, role, check_grants=False)
        db = self.bot.db
        keys = (guild.id, role.id)
        async with db.transaction() as conn:
            async with conn.execute(
                "SELECT capabilities FROM staff_configuration WHERE guild_id=? AND role_id=?",
                keys,
            ) as cursor:
                row = await cursor.fetchone()
            if row is None:
                raise UserError("Register this role with `staff add` first.")
            flags = set(row["capabilities"].split(","))
            (flags.add if enabled else flags.discard)(capability)
            await conn.execute(
                "UPDATE staff_configuration SET capabilities=? WHERE guild_id=? AND role_id=?",
                (",".join(flag for flag in CAPABILITIES if flag in flags), *keys),
            )
        await audit(
            db,
            guild,
            "moderation",
            "staff_capability_changed",
            actor,
            role.id,
            details=f"{capability}: {enabled}",
        )
        await respond(
            ctx,
            f"`{capability}` {'enabled' if enabled else 'disabled'} for {role.mention}.",
        )

    @staff.command(
        name="history",
        description="Show recent bot actions for all moderators or one Discord user ID.",
    )
    async def history(
        self,
        ctx,
        moderator_id: str | None = None,
        page: commands.Range[int, 1, 500] = 1,
    ):
        guild, _, _ = await require(ctx, ("administrator",))
        db = self.bot.db
        start = (page - 1) * 10
        sql = "SELECT * FROM moderation_history WHERE guild_id=?"
        params = (guild.id,)
        if moderator_id:
            sql += " AND actor_id=?"
            params += (snowflake(moderator_id),)
        rows = await db.fetchall(
            sql + " ORDER BY id DESC LIMIT 10 OFFSET ?", (*params, start)
        )
        lines = []
        for row in rows:
            date = (
                datetime.fromisoformat(row["created_at"])
                .astimezone(self.bot.settings.timezone)
                .strftime("%Y-%m-%d %H:%M %Z")
            )
            target = f" → `{row['target_id']}`" if row["target_id"] is not None else ""
            reason = safe_text(
                " · ".join(filter(None, (row["reason"], row["details"]))), 140
            )
            lines.append(
                f"**#{row['id']} {row['action'].replace('_', ' ')}** · {date}\n`{row['actor_id']}`{target} {reason}"
            )
        await respond(
            ctx,
            embed=card(
                f"Staff action history · page {page}",
                "\n".join(lines) or "No recorded actions on this page.",
            ),
        )


async def setup(bot):
    await bot.add_cog(Staff(bot))
