"""Explicit role permission editing and reusable non-Administrator presets."""

import re

import discord
from discord.ext import commands

from utils.audit import audit
from utils.checks import (
    SENSITIVE_PERMISSIONS,
    UserError,
    audit_reason,
    require,
    require_grantable,
    require_role,
)
from utils.ui import card, confirm, respond


def preset_name(name: str) -> str:
    name = name.lower().strip()
    if not re.fullmatch(r"[a-z0-9_-]{1,40}", name):
        raise UserError("Use a name of 1–40 letters, digits, underscores, or hyphens.")
    return name


def select_permissions(value: str) -> discord.Permissions:
    value = value.lower().strip()
    if value == "none":
        return discord.Permissions.none()
    names = [name.strip().replace(" ", "_") for name in value.split(",")]
    bad = [name for name in names if name not in discord.Permissions.VALID_FLAGS]
    if bad:
        raise UserError(
            "Use comma-separated Discord permission names such as `manage_messages, kick_members`, or `none`."
        )
    return discord.Permissions(**dict.fromkeys(names, True))


def permission_lines(permissions: discord.Permissions) -> str:
    return (
        "\n".join(
            f"{'⚠️ ' if getattr(SENSITIVE_PERMISSIONS, name) else ''}{name.replace('_', ' ').title()}"
            for name, enabled in permissions
            if enabled
        )
        or "None"
    )


def permission_difference(first: discord.Permissions, second: discord.Permissions):
    return discord.Permissions(first.value & ~second.value), discord.Permissions(
        second.value & ~first.value
    )


class Permissions(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_group(
        description="Inspect and edit role permissions and permission presets."
    )
    async def permissions(self, ctx):
        await respond(
            ctx,
            "Choose a permission subcommand. Use `permissions dangerous` to review sensitive flags.",
        )

    @permissions.command(name="view", description="Show enabled permissions on a role.")
    async def view(self, ctx, role: discord.Role):
        await require(ctx, ("manage_roles",), scope="roles")
        await respond(
            ctx,
            embed=card(
                "Role permissions",
                f"{role.mention}\n\n{permission_lines(role.permissions)}",
            ),
        )

    @permissions.command(
        name="dangerous", description="Show elevated role permissions."
    )
    async def dangerous(self, ctx, role: discord.Role | None = None):
        await require(ctx, ("manage_roles",), scope="roles")
        selected = (
            role.permissions & SENSITIVE_PERMISSIONS if role else SENSITIVE_PERMISSIONS
        )
        await respond(
            ctx, embed=card("Sensitive Discord permissions", permission_lines(selected))
        )

    @permissions.command(
        name="compare", description="Compare enabled permissions on two roles."
    )
    async def compare(self, ctx, first: discord.Role, second: discord.Role):
        await require(ctx, ("manage_roles",), scope="roles")
        left, right = permission_difference(first.permissions, second.permissions)
        await respond(
            ctx,
            embed=card(
                "Role permission comparison",
                f"**Only on** {first.mention}\n{permission_lines(left)}\n\n**Only on** {second.mention}\n{permission_lines(right)}",
            ),
        )

    @permissions.command(
        name="edit", description="Enable or disable comma-separated permission flags."
    )
    async def edit(self, ctx, role: discord.Role, enabled: bool, *, flags: str):
        selected = select_permissions(flags)
        if selected.administrator and enabled:
            raise UserError(
                "Administrator grants must be handled directly in Discord server settings."
            )

        def new_permissions(current):
            return (
                current | selected
                if enabled
                else permission_difference(current, selected)[0]
            )

        await self._change(ctx, role, new_permissions, "role_permissions_edited")

    @permissions.command(
        name="preset",
        description="Save comma-separated flags as a new permission preset.",
    )
    async def preset(self, ctx, name: str, *, flags: str):
        guild, actor, me = await require(ctx, ("manage_roles",), scope="roles")
        name = preset_name(name)
        value = select_permissions(flags)
        if value.administrator:
            raise UserError("Administrator cannot be saved in a permission preset.")
        require_grantable(actor, me, value)
        added = await self.bot.db.execute(
            "INSERT OR IGNORE INTO permission_presets VALUES (?, ?, ?)",
            (guild.id, name, value.value),
        )
        if not added:
            raise UserError("A preset already uses this name. Choose a new name.")
        await audit(
            self.bot.db,
            guild,
            "roles",
            "permission_preset_created",
            actor,
            details=name,
        )
        await respond(ctx, f"Saved preset `{name}`.")

    @permissions.command(name="presets", description="List saved permission presets.")
    async def presets(self, ctx):
        guild, _, _ = await require(ctx, ("manage_roles",), scope="roles")
        rows = await self.bot.db.fetchall(
            "SELECT name FROM permission_presets WHERE guild_id = ? ORDER BY name LIMIT 50",
            (guild.id,),
        )
        await respond(
            ctx,
            embed=card(
                "Permission presets",
                "\n".join(f"`{r['name']}`" for r in rows) or "No presets configured.",
            ),
        )

    @permissions.command(
        name="apply", description="Replace a role's permissions with a saved preset."
    )
    async def apply(self, ctx, role: discord.Role, name: str):
        guild, _, _ = await require(ctx, ("manage_roles",), scope="roles")
        row = await self.bot.db.fetchone(
            "SELECT permissions FROM permission_presets WHERE guild_id = ? AND name = ?",
            (guild.id, preset_name(name)),
        )
        if not row:
            raise UserError("This permission preset does not exist.")
        value = discord.Permissions(row["permissions"])
        await self._change(ctx, role, lambda _: value, "permission_preset_applied")

    async def _change(self, ctx, role, transform, action):
        guild, actor, me = await require(
            ctx, ("manage_roles",), ("manage_roles",), scope="roles"
        )
        require_role(actor, me, role)
        initial = role.permissions
        value = transform(initial)
        added, removed = permission_difference(value, initial)
        if not (added.value or removed.value):
            return await respond(ctx, "The role already has the requested permissions.")
        if added.administrator:
            raise UserError(
                "Administrator grants must be handled directly in Discord server settings."
            )
        require_grantable(actor, me, value)

        if (added | removed) & SENSITIVE_PERMISSIONS != discord.Permissions.none():
            cancelled = await confirm(
                ctx,
                f"Update sensitive permissions for {role.mention}?\n"
                f"**Add**\n{permission_lines(added)[:650]}\n**Remove**\n{permission_lines(removed)[:650]}",
            )
            if cancelled:
                return await respond(ctx, cancelled)
        else:
            await ctx.defer(ephemeral=True)
        guild, actor, me = await require(
            ctx, ("manage_roles",), ("manage_roles",), scope="roles"
        )
        role = guild.get_role(role.id)
        if role is None or role.permissions != initial:
            raise UserError(
                "The role or its permissions changed. Review the current role and try again."
            )
        require_role(actor, me, role)
        require_grantable(actor, me, value)
        if (value & SENSITIVE_PERMISSIONS).value:
            row = await self.bot.db.fetchone(
                "SELECT 1 FROM auto_roles WHERE guild_id = ? AND role_id = ?",
                (guild.id, role.id),
            )
            if row:
                raise UserError(
                    "Remove this role from default join roles before granting sensitive permissions."
                )
        await role.edit(
            permissions=value, reason=audit_reason(actor, "Update role permissions")
        )
        await audit(
            self.bot.db,
            guild,
            "roles",
            action,
            actor,
            role.id,
            details=f"Added {added.value}; removed {removed.value}",
        )
        await respond(ctx, f"Updated permissions for {role.mention}.")


async def setup(bot):
    await bot.add_cog(Permissions(bot))
