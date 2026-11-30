"""Role management with actor and bot hierarchy checks."""

import re

import discord
from discord.ext import commands

from utils.audit import audit
from utils.checks import UserError, audit_reason, require, require_role, require_target
from utils.ui import card, confirm, respond, safe_text


def color_hex(value: str) -> int:
    if not re.fullmatch(r"#?[0-9a-fA-F]{6}", value):
        raise UserError("Enter a six-digit hex color such as #8B5CF6.")
    return int(value.removeprefix("#"), 16)


def role_name(value: str) -> str:
    value = value.strip()
    if not 1 <= len(value) <= 100 or value in {"@everyone", "@here"}:
        raise UserError("Enter a role name between 1 and 100 characters.")
    return value


class Roles(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_group(description="Manage server roles.")
    async def role(self, ctx):
        await respond(
            ctx, "Choose a role subcommand. Use `role list` to view the server roles."
        )

    @role.command(name="create", description="Create a role with no permissions.")
    async def create(self, ctx, name: str, color: str = "#000000"):
        guild, actor, _ = await require(
            ctx, ("manage_roles",), ("manage_roles",), scope="roles"
        )
        name = role_name(name)
        colour = color_hex(color)
        await ctx.defer(ephemeral=True)
        role = await guild.create_role(
            name=name,
            colour=discord.Colour(colour),
            permissions=discord.Permissions.none(),
            reason=audit_reason(actor, "Create role"),
        )
        await self._done(
            ctx, guild, actor, "role_created", role, f"Created {role.mention}."
        )

    @role.command(
        name="delete", description="Delete a manageable role after confirmation."
    )
    async def delete(self, ctx, role: discord.Role):
        _, actor, me = await require(
            ctx, ("manage_roles",), ("manage_roles",), scope="roles"
        )
        require_role(actor, me, role)
        cancelled = await confirm(
            ctx, f"Permanently delete **{safe_text(role.name, 100)}** (ID {role.id})?"
        )
        if cancelled:
            return await respond(ctx, cancelled)
        guild, actor, me = await require(
            ctx, ("manage_roles",), ("manage_roles",), scope="roles"
        )
        role = guild.get_role(role.id)
        if role is None:
            raise UserError("This role no longer exists.")
        require_role(actor, me, role)
        await role.delete(reason=audit_reason(actor, "Delete role"))
        await self._done(
            ctx,
            guild,
            actor,
            "role_deleted",
            role,
            f"Deleted **{safe_text(role.name, 100)}**.",
        )

    @role.command(name="add", description="Assign a manageable role to a member.")
    async def add(self, ctx, member: discord.Member, role: discord.Role):
        await self._assign(ctx, member, role, True)

    @role.command(name="remove", description="Remove a manageable role from a member.")
    async def remove(self, ctx, member: discord.Member, role: discord.Role):
        await self._assign(ctx, member, role, False)

    async def _assign(self, ctx, member, role, add):
        guild, actor, me = await require(
            ctx, ("manage_roles",), ("manage_roles",), scope="roles"
        )
        require_target(actor, me, member)
        require_role(actor, me, role)
        await ctx.defer(ephemeral=True)
        operation = member.add_roles if add else member.remove_roles
        await operation(
            role, reason=audit_reason(actor, "Assign role" if add else "Remove role")
        )
        await self._done(
            ctx,
            guild,
            actor,
            "role_assigned" if add else "role_removed",
            role,
            f"{'Assigned' if add else 'Removed'} {role.mention} for user `{member.id}`.",
            f"Member {member.id}",
        )

    @role.command(name="rename", description="Change a manageable role's name.")
    async def rename(self, ctx, role: discord.Role, *, name: str):
        guild, actor, me = await require(
            ctx, ("manage_roles",), ("manage_roles",), scope="roles"
        )
        require_role(actor, me, role)
        name = role_name(name)
        await ctx.defer(ephemeral=True)
        await role.edit(name=name, reason=audit_reason(actor, "Rename role"))
        await self._done(
            ctx,
            guild,
            actor,
            "role_renamed",
            role,
            f"Renamed {role.mention} to **{safe_text(name, 100)}**.",
            name,
        )

    @role.command(name="color", description="Change a manageable role's color.")
    async def color(self, ctx, role: discord.Role, color: str):
        guild, actor, me = await require(
            ctx, ("manage_roles",), ("manage_roles",), scope="roles"
        )
        require_role(actor, me, role)
        colour = color_hex(color)
        await ctx.defer(ephemeral=True)
        await role.edit(
            colour=discord.Colour(colour),
            reason=audit_reason(actor, "Change role color"),
        )
        await self._done(
            ctx,
            guild,
            actor,
            "role_color",
            role,
            f"Set {role.mention} to `#{colour:06X}`.",
            f"#{colour:06X}",
        )

    @role.command(name="info", description="Show role properties.")
    async def info(self, ctx, role: discord.Role):
        await require(ctx, ("manage_roles",), scope="roles")
        await respond(
            ctx,
            embed=card(
                safe_text(role.name, 100),
                f"ID `{role.id}`\nPosition {role.position}\nColor `#{role.colour.value:06X}`\n"
                f"Managed {'yes' if role.managed else 'no'}\nMembers {len(role.members)}",
            ),
        )

    @role.command(name="list", description="List roles, highest first.")
    async def list_roles(self, ctx, page: commands.Range[int, 1, 20] = 1):
        guild, _, _ = await require(ctx, ("manage_roles",), scope="roles")
        roles = list(reversed(guild.roles))
        start = (page - 1) * 20
        if start >= len(roles):
            raise UserError("There are no roles on that page.")
        lines = [
            f"{role.position} · {role.mention} · `{role.id}`"
            for role in roles[start : start + 20]
        ]
        await respond(
            ctx,
            embed=card(
                f"Roles · page {page} of {(len(roles) + 19) // 20}", "\n".join(lines)
            ),
        )

    @role.command(
        name="position",
        description="Move a role to a position below the actor and the bot.",
    )
    async def position(
        self, ctx, role: discord.Role, position: commands.Range[int, 1, 500]
    ):
        guild, actor, me = await require(
            ctx, ("manage_roles",), ("manage_roles",), scope="roles"
        )
        require_role(actor, me, role)
        ceiling = (
            me.top_role.position
            if actor.id == guild.owner_id
            else min(actor.top_role.position, me.top_role.position)
        )
        if position >= ceiling:
            raise UserError("Choose a position below both required hierarchy limits.")
        await ctx.defer(ephemeral=True)
        await role.edit(position=position, reason=audit_reason(actor, "Move role"))
        await self._done(
            ctx,
            guild,
            actor,
            "role_position",
            role,
            f"Moved {role.mention} to position {position}.",
            str(position),
        )

    async def _done(self, ctx, guild, actor, action, role, message, details=""):
        await audit(
            self.bot.db, guild, "roles", action, actor, role.id, details=details
        )
        await respond(ctx, message)


async def setup(bot):
    await bot.add_cog(Roles(bot))
