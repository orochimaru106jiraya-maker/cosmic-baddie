"""Private tickets, persistent components, and auditable state changes."""

import asyncio
import io
import logging
import re
from typing import Literal

import discord
from discord.ext import commands

from cogs.ticket_views import (
    KINDS,
    LegacyTicketPanel,
    TicketControls,
    TicketIntake,
    TicketPanel,
)
from utils.audit import describe, publish
from utils.checks import (
    UserError,
    audit_reason,
    has_scope,
    require,
    require_permissions,
    require_role,
)
from utils.ui import card, respond, safe_text

log = logging.getLogger(__name__)
Kind = Literal["general", "complaint", "staff", "prize"]
CHANNEL_PERMS = (
    "view_channel",
    "send_messages",
    "read_message_history",
    "attach_files",
    "embed_links",
)
MANAGE_PERMS = (*CHANNEL_PERMS, "manage_channels", "manage_roles")
TRANSCRIPT_LINES = 2000
TRANSCRIPT_BYTES = 7 * 1024 * 1024


def access(opened: bool) -> discord.PermissionOverwrite:
    return discord.PermissionOverwrite(
        view_channel=True,
        read_message_history=True,
        send_messages=opened,
        attach_files=opened,
        send_messages_in_threads=False,
        create_public_threads=False,
        create_private_threads=False,
    )


def ticket_channel_name(name: str) -> str:
    name = "-".join(name.lower().split())
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", name):
        raise UserError(
            "Use 1–100 letters, numbers, hyphens, or underscores. Start with a letter or number."
        )
    return name


async def ticket_event(conn, ticket_id, actor_id, action, details=""):
    await conn.execute(
        "INSERT INTO ticket_events (ticket_id, actor_id, action, details) VALUES (?, ?, ?, ?)",
        (ticket_id, actor_id, action, details),
    )


class Tickets(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._locks = {}
        self.panel = TicketPanel(self)
        self.legacy_panel = LegacyTicketPanel(self)
        self.controls = TicketControls(self)

    async def cog_load(self):
        self.bot.add_view(self.panel)
        self.bot.add_view(self.legacy_panel)
        self.bot.add_view(self.controls)

    async def cog_unload(self):
        self.panel.stop()
        self.legacy_panel.stop()
        self.controls.stop()

    def component_member(self, interaction):
        if not self.bot.can_dispatch():
            raise UserError("The bot is shutting down. Try again after it restarts.")
        if interaction.guild is None or not isinstance(
            interaction.user, discord.Member
        ):
            raise UserError("This ticket control is only available in a server.")
        return interaction.guild, interaction.guild.get_member(
            interaction.user.id
        ) or interaction.user

    def lock_for(self, guild_id):
        return self._locks.setdefault(guild_id, asyncio.Lock())

    @commands.hybrid_group(description="Configure and manage private tickets.")
    async def ticket(self, ctx):
        await respond(
            ctx,
            "Use `ticket create` to open a ticket or `ticket settings` to review its configuration.",
        )

    @ticket.command(
        name="setup",
        description="Set a default ticket category, staff role, and duplicate policy.",
    )
    async def setup_tickets(
        self,
        ctx,
        category: discord.CategoryChannel,
        staff_role: discord.Role,
        allow_multiple: bool = False,
    ):
        guild, actor, me = await require(ctx, ("administrator",), MANAGE_PERMS)
        await self.set_category(
            guild, actor, me, "", category, staff_role, allow_multiple
        )
        await respond(
            ctx,
            f"Default tickets use {category.mention} and staff role {staff_role.mention}. Use `ticket panel` to post a panel.",
        )

    @ticket.command(
        name="category",
        description="Set a separate Discord category and staff role for a ticket type.",
    )
    async def category(
        self,
        ctx,
        kind: Kind,
        category: discord.CategoryChannel,
        staff_role: discord.Role,
    ):
        guild, actor, me = await require(ctx, ("administrator",), MANAGE_PERMS)
        await self.set_category(guild, actor, me, kind, category, staff_role)
        await respond(
            ctx,
            f"{KINDS[kind]} uses {category.mention} and staff role {staff_role.mention}.",
        )

    async def set_category(
        self, guild, actor, me, kind, category, staff_role, allow_multiple=False
    ):
        require_role(actor, me, staff_role, check_grants=False)
        require_permissions(me, ("view_channel", "manage_channels"), category)
        db = self.bot.db
        async with db.transaction() as conn:
            async with conn.execute(
                "SELECT 1 FROM auto_roles WHERE guild_id = ? AND role_id = ?",
                (guild.id, staff_role.id),
            ) as cursor:
                if await cursor.fetchone():
                    raise UserError(
                        "A default join role cannot be a ticket staff role."
                    )
            await conn.execute(
                "INSERT INTO ticket_settings VALUES (?, ?, ?, ?, ?) ON CONFLICT(guild_id, kind) "
                "DO UPDATE SET category_id=excluded.category_id, staff_role_id=excluded.staff_role_id, allow_multiple=excluded.allow_multiple",
                (guild.id, kind, category.id, staff_role.id, allow_multiple),
            )
        await publish(
            db,
            guild,
            "tickets",
            "Ticket configuration changed",
            describe(
                actor,
                staff_role.id,
                details=f"Type {kind or 'default'}; category {category.id}",
            ),
        )

    @ticket.command(
        name="settings",
        description="Show ticket categories, staff roles, and duplicate policy.",
    )
    async def settings(self, ctx):
        guild, _, _ = await require(ctx, ("administrator",))
        rows = await self.bot.db.fetchall(
            "SELECT * FROM ticket_settings WHERE guild_id = ? ORDER BY kind",
            (guild.id,),
        )
        lines = [
            f"**{KINDS.get(row['kind'], 'Default')}** <#{row['category_id']}> · <@&{row['staff_role_id']}>"
            + (
                f" · Multiple open tickets {'allowed' if row['allow_multiple'] else 'disabled'}"
                if not row["kind"]
                else ""
            )
            for row in rows
        ]
        await respond(
            ctx,
            embed=card(
                "Ticket settings",
                "\n".join(lines) or "Use `ticket setup` to configure tickets.",
            ),
        )

    @ticket.command(
        name="panel",
        description="Post a customizable support dropdown in a text channel.",
    )
    async def post_panel(
        self,
        ctx,
        channel: discord.TextChannel,
        title: str = "Cosmic Support Desk",
        *,
        instructions: str = "Choose a category and tell us what you need. Your request opens a private support channel.",
    ):
        guild, _, _ = await require(
            ctx,
            ("administrator",),
            ("view_channel", "send_messages", "embed_links"),
            channel=channel,
        )
        if not await self.bot.db.fetchone(
            "SELECT 1 FROM ticket_settings WHERE guild_id = ? AND kind = ''",
            (guild.id,),
        ):
            raise UserError("Run `ticket setup` before posting a panel.")
        if (
            not 1 <= len(title.strip()) <= 100
            or not 1 <= len(instructions.strip()) <= 750
        ):
            raise UserError(
                "Use a title of 1–100 characters and instructions of 1–750 characters."
            )
        await ctx.defer(ephemeral=True)
        await channel.send(
            embed=card(title.strip(), instructions.strip()),
            view=self.panel,
        )
        await respond(ctx, f"Posted the ticket panel in {channel.mention}.")

    @ticket.command(
        name="form",
        description="Set the details question for a ticket type, or omit it to reset.",
    )
    async def form(self, ctx, kind: Kind, *, prompt: str | None = None):
        guild, _, _ = await require(ctx, ("administrator",))
        db = self.bot.db
        if prompt is None:
            await db.execute(
                "DELETE FROM ticket_forms WHERE guild_id=? AND kind=?", (guild.id, kind)
            )
            await respond(ctx, f"Restored the default question for **{KINDS[kind]}**.")
            return
        prompt = " ".join(prompt.split())
        if not 1 <= len(prompt) <= 45:
            raise UserError("Use a question of 1–45 characters.")
        await db.execute(
            "INSERT INTO ticket_forms (guild_id, kind, prompt) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, kind) DO UPDATE SET prompt=excluded.prompt",
            (guild.id, kind, prompt),
        )
        await respond(ctx, f"Updated the **{KINDS[kind]}** intake question.")

    @ticket.command(
        name="create", description="Open a private ticket of the selected type."
    )
    async def create(self, ctx, kind: Kind):
        if ctx.interaction:
            await self.begin_ticket(ctx.interaction, kind)
            return
        guild, actor, _ = await require(ctx)
        await respond(ctx, await self.open_ticket(guild, actor, kind))

    async def begin_ticket(self, interaction, kind):
        guild, _ = self.component_member(interaction)
        if kind not in KINDS:
            raise UserError("This ticket type is unavailable.")
        db = self.bot.db
        if not await db.fetchone(
            "SELECT 1 FROM ticket_settings WHERE guild_id = ? AND kind = ''",
            (guild.id,),
        ):
            raise UserError("An administrator needs to run `ticket setup` first.")
        form = await db.fetchone(
            "SELECT prompt FROM ticket_forms WHERE guild_id=? AND kind=?",
            (guild.id, kind),
        )
        prompt = form["prompt"] if form else "What do you need help with?"
        await interaction.response.send_modal(TicketIntake(self, kind, prompt))

    async def open_ticket(self, guild, opener, kind, *, subject=None, details=None):
        if kind not in KINDS or guild.me is None:
            raise UserError("This ticket type is unavailable.")
        db = self.bot.db
        async with self.lock_for(guild.id):
            default = await db.fetchone(
                "SELECT * FROM ticket_settings WHERE guild_id = ? AND kind = ''",
                (guild.id,),
            )
            if default is None:
                raise UserError("An administrator needs to run `ticket setup` first.")
            config = (
                await db.fetchone(
                    "SELECT * FROM ticket_settings WHERE guild_id = ? AND kind = ?",
                    (guild.id, kind),
                )
                or default
            )
            if not default["allow_multiple"]:
                existing = await self.find_open_channel(guild, opener.id)
                if existing:
                    raise UserError(
                        f"You already have an open ticket in {existing.mention}."
                    )
            category = guild.get_channel(config["category_id"])
            staff = guild.get_role(config["staff_role_id"])
            if (
                not isinstance(category, discord.CategoryChannel)
                or staff is None
                or staff.is_default()
            ):
                raise UserError(
                    "The ticket category or staff role is missing. Ask an administrator to update ticket settings."
                )
            require_permissions(guild.me, MANAGE_PERMS)
            require_permissions(guild.me, ("view_channel", "manage_channels"), category)
            channel = await guild.create_text_channel(
                f"ticket-{kind}-{opener.id}",
                category=category,
                overwrites={
                    guild.default_role: discord.PermissionOverwrite(view_channel=False),
                    guild.me: discord.PermissionOverwrite(
                        **dict.fromkeys(MANAGE_PERMS, True)
                    ),
                    opener: access(True),
                    staff: discord.PermissionOverwrite(
                        **dict.fromkeys(CHANNEL_PERMS, True)
                    ),
                },
                reason=audit_reason(opener, f"Open {kind} ticket"),
            )
            try:
                async with db.transaction() as conn:
                    async with conn.execute(
                        "INSERT INTO tickets (guild_id, channel_id, opener_id, kind, staff_role_id, status, subject, intake_details) "
                        "VALUES (?, ?, ?, ?, ?, 'open', ?, ?)",
                        (
                            guild.id,
                            channel.id,
                            opener.id,
                            kind,
                            staff.id,
                            subject,
                            details,
                        ),
                    ) as cursor:
                        ticket_id = cursor.lastrowid
                    await ticket_event(conn, ticket_id, opener.id, "create", kind)
            except (Exception, asyncio.CancelledError):
                try:
                    await channel.delete(
                        reason="Ticket creation failed before it could be recorded."
                    )
                except discord.HTTPException:
                    log.exception(
                        "Could not remove incomplete ticket channel %s", channel.id
                    )
                raise
            message = f"Created {channel.mention}. The Close button is in the ticket."
            intro = (
                f"**{KINDS[kind]} · Ticket #{ticket_id}**\nOpened by {opener.mention}."
            )
            if subject and details:
                intro += (
                    f"\n\n**{safe_text(subject, 160)}**\n{safe_text(details, 1400)}"
                )
            else:
                intro += " Describe what you need help with."
            try:
                await self.send_controls(channel, intro)
            except discord.HTTPException:
                log.exception(
                    "Could not post controls for ticket %s in channel %s.",
                    ticket_id,
                    channel.id,
                )
                message = (
                    f"Created {channel.mention}. I couldn't post the buttons there. "
                    "Use `/ticket close` in the ticket, or run `/ticket controls` "
                    "there to retry posting them."
                )
        await publish(
            db,
            guild,
            "tickets",
            "Ticket opened",
            describe(
                opener, channel.id, details=f"Ticket #{ticket_id} · {KINDS[kind]}"
            ),
        )
        return message

    async def send_controls(self, channel, message):
        await channel.send(
            message,
            view=self.controls,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def find_open_channel(self, guild, opener_id):
        db = self.bot.db
        rows = await db.fetchall(
            "SELECT id, channel_id FROM tickets WHERE guild_id=? AND opener_id=? AND status='open'",
            (guild.id, opener_id),
        )
        for row in rows:
            try:
                return guild.get_channel(
                    row["channel_id"]
                ) or await guild.fetch_channel(row["channel_id"])
            except discord.NotFound:
                async with db.transaction() as conn:
                    await conn.execute(
                        "UPDATE tickets SET status='deleted', closed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id=?",
                        (row["id"],),
                    )
                    await ticket_event(conn, row["id"], None, "channel_missing")
        return None

    async def current_ticket(self, guild, actor, channel, *, staff_only=False):
        if (
            not isinstance(channel, discord.TextChannel)
            or not channel.permissions_for(actor).view_channel
        ):
            raise UserError("Use this action in a ticket channel you can access.")
        row = await self.bot.db.fetchone(
            "SELECT * FROM tickets WHERE guild_id = ? AND channel_id = ? AND status != 'deleted'",
            (guild.id, channel.id),
        )
        if not row:
            raise UserError("This channel is not an active ticket record.")
        staff = actor.guild_permissions.administrator or (
            any(role.id == row["staff_role_id"] for role in actor.roles)
            and await has_scope(self.bot.db, actor, "tickets")
        )
        if not staff and (staff_only or row["opener_id"] != actor.id):
            raise UserError(
                "Only authorized ticket staff or the ticket opener can use this action. Some actions require staff."
            )
        return row

    @ticket.command(name="close", description="Close a ticket and notify the opener.")
    async def close(self, ctx, *, reason: str = "No reason provided"):
        await self.command_update(ctx, "close", reason=reason)

    @ticket.command(
        name="controls",
        description="Post the Close, Claim, Reopen, and Transcript buttons here.",
    )
    async def post_controls(self, ctx):
        guild, actor, me = await require(ctx)
        await ctx.defer(ephemeral=True)
        channel = ctx.channel
        row = await self.current_ticket(guild, actor, channel)
        require_permissions(me, ("view_channel", "send_messages"), channel)
        await self.send_controls(channel, f"**Ticket #{row['id']} controls**")
        await respond(ctx, "Posted the ticket controls in this channel.")

    @ticket.command(
        name="info",
        description="Show this ticket's status, assigned staff, and intake.",
    )
    async def info(self, ctx):
        guild, actor, _ = await require(ctx)
        row = await self.current_ticket(guild, actor, ctx.channel)
        assignee = f"<@{row['claimed_by']}>" if row["claimed_by"] else "Unclaimed"
        text = (
            f"**Category** {KINDS[row['kind']]}\n"
            f"**Status** {row['status'].capitalize()}\n"
            f"**Opened by** <@{row['opener_id']}>\n"
            f"**Assigned to** {assignee}"
        )
        if row["subject"] and row["intake_details"]:
            text += f"\n\n**{safe_text(row['subject'], 160)}**\n{safe_text(row['intake_details'], 1400)}"
        await respond(ctx, text)

    @ticket.command(
        name="rename", description="Rename this ticket channel as ticket staff."
    )
    async def rename(self, ctx, *, name: str):
        await self.command_update(ctx, "rename", name=ticket_channel_name(name))

    @ticket.command(name="reopen", description="Reopen a closed ticket.")
    async def reopen(self, ctx):
        await self.command_update(ctx, "reopen")

    @ticket.command(
        name="claim", description="Claim this ticket as an authorized staff member."
    )
    async def claim(self, ctx):
        await self.command_update(ctx, "claim")

    @ticket.command(name="add", description="Give a member access to this open ticket.")
    async def add(self, ctx, member: discord.Member):
        await self.command_update(ctx, "add", member=member)

    @ticket.command(
        name="remove", description="Remove a guest's explicit access to this ticket."
    )
    async def remove(self, ctx, member: discord.Member):
        await self.command_update(ctx, "remove", member=member)

    async def command_update(self, ctx, action, **kwargs):
        guild, actor, _ = await require(ctx)
        await ctx.defer(ephemeral=True)
        result = await self.update(guild, actor, ctx.channel, action, **kwargs)
        await respond(ctx, result)

    async def update(
        self, guild, actor, channel, action, *, member=None, reason="", name=None
    ):
        db = self.bot.db
        if not isinstance(channel, discord.TextChannel):
            raise UserError("Use this action in a ticket text channel.")
        async with self.lock_for(guild.id):
            actor = guild.get_member(actor.id) or actor
            row = await self.current_ticket(
                guild,
                actor,
                channel,
                staff_only=action in {"claim", "add", "remove", "rename"},
            )
            channel = await guild.fetch_channel(channel.id)
            if not channel.permissions_for(actor).view_channel:
                raise UserError("You no longer have access to this ticket.")
            keys = (row["id"],)
            opened = row["status"] == "open"
            details = f"Ticket #{row['id']}"
            if action in {"close", "reopen"}:
                if opened == (action == "reopen"):
                    raise UserError(f"This ticket is already {row['status']}.")
                if action == "reopen":
                    default = await db.fetchone(
                        "SELECT allow_multiple FROM ticket_settings WHERE guild_id=? AND kind=''",
                        (guild.id,),
                    )
                    if (not default or not default[0]) and await self.find_open_channel(
                        guild, row["opener_id"]
                    ):
                        raise UserError(
                            "Close the opener's other open ticket before reopening this one."
                        )
                await self.set_status(
                    guild, actor, channel, row, action == "reopen", reason
                )
            elif action == "claim":
                if not opened:
                    raise UserError("Reopen this ticket before claiming it.")
                if row["claimed_by"]:
                    raise UserError(
                        f"This ticket is already claimed by user `{row['claimed_by']}`."
                    )
                async with db.transaction() as conn:
                    await conn.execute(
                        "UPDATE tickets SET claimed_by=? WHERE id=?", (actor.id, *keys)
                    )
                    await ticket_event(conn, row["id"], actor.id, "claim")
            elif action == "rename":
                if name == channel.name:
                    return f"That ticket is already named **{safe_text(name)}**."
                require_permissions(guild.me, ("manage_channels",), channel)
                change = f"{channel.name} → {name}"
                await channel.edit(
                    name=name, reason=audit_reason(actor, "Rename ticket")
                )
                await ticket_event(db, row["id"], actor.id, "rename", change)
                details = f"{details} · {change}"
            else:
                if action == "add" and not opened:
                    raise UserError("Reopen this ticket before adding guests.")
                await self.change_guest(
                    guild, actor, channel, row, member, action == "add"
                )
        await publish(
            db,
            guild,
            "tickets",
            f"Ticket {action}",
            describe(actor, channel.id, reason, details),
        )
        if action == "close":
            try:
                await channel.send(
                    embed=card(
                        "Ticket closed",
                        f"Closed by user `{actor.id}`. {safe_text(reason)}",
                    )
                )
            except discord.HTTPException:
                log.warning(
                    "Could not post close notice in ticket channel %s", channel.id
                )
            return await self.notify_close(guild, row, reason)
        return {
            "reopen": "Ticket reopened.",
            "claim": f"Ticket claimed by user `{actor.id}`.",
            "rename": f"Renamed this ticket to {channel.mention}.",
            "add": "Guest access added.",
            "remove": "The guest's explicit access was removed.",
        }[action]

    async def set_status(self, guild, actor, channel, row, opened, reason):
        db = self.bot.db
        require_permissions(guild.me, ("manage_roles", "manage_channels"), channel)
        guests = await db.fetchall(
            "SELECT member_id FROM ticket_members WHERE ticket_id = ?", (row["id"],)
        )
        ids = {row["opener_id"], *(guest["member_id"] for guest in guests)}
        before = channel.overwrites
        after = dict(before)
        ticket_overwrite = access(opened)
        updates = {flag: state for flag, state in ticket_overwrite if state is not None}
        found = set()
        for target, overwrite in after.items():
            if (
                target.id in ids
                and not isinstance(target, discord.Role)
                and getattr(target, "type", None) is not discord.Role
            ):
                revised = discord.PermissionOverwrite.from_pair(*overwrite.pair())
                revised.update(**updates)
                after[target] = revised
                found.add(target.id)
        for member_id in ids - found:
            member = guild.get_member(member_id)
            if member:
                after[member] = access(opened)
        action = "reopen" if opened else "close"
        await channel.edit(
            overwrites=after, reason=audit_reason(actor, f"{action} ticket")
        )
        try:
            async with db.transaction() as conn:
                await conn.execute(
                    "UPDATE tickets SET status=?, claimed_by=CASE WHEN ? THEN NULL ELSE claimed_by END, "
                    "closed_at=CASE WHEN ? THEN NULL ELSE strftime('%Y-%m-%dT%H:%M:%fZ','now') END WHERE id=?",
                    ("open" if opened else "closed", opened, opened, row["id"]),
                )
                await ticket_event(conn, row["id"], actor.id, action, reason)
        except (Exception, asyncio.CancelledError):
            await self.restore_overwrites(channel, before)
            raise

    async def change_guest(self, guild, actor, channel, row, member, add):
        if member.id in {row["opener_id"], guild.me.id}:
            raise UserError("The opener and the bot are permanent ticket participants.")
        require_permissions(guild.me, ("manage_roles", "manage_channels"), channel)
        db = self.bot.db
        keys = (row["id"], member.id)
        guest = await db.fetchone(
            "SELECT 1 FROM ticket_members WHERE ticket_id=? AND member_id=?", keys
        )
        previous = channel.overwrites_for(member)
        if add and (
            guest
            or not previous.is_empty()
            or channel.permissions_for(member).view_channel
        ):
            raise UserError(
                "This member already has access or a custom channel permission override."
            )
        if not add and not guest:
            raise UserError("This member has no explicit ticket guest access.")
        await channel.set_permissions(
            member,
            overwrite=access(True) if add else None,
            reason=audit_reason(actor, "Update ticket guest"),
        )
        try:
            async with db.transaction() as conn:
                if add:
                    await conn.execute("INSERT INTO ticket_members VALUES (?, ?)", keys)
                else:
                    await conn.execute(
                        "DELETE FROM ticket_members WHERE ticket_id=? AND member_id=?",
                        keys,
                    )
                await ticket_event(
                    conn,
                    row["id"],
                    actor.id,
                    "add" if add else "remove",
                    str(member.id),
                )
        except (Exception, asyncio.CancelledError):
            try:
                await channel.set_permissions(
                    member,
                    overwrite=None if previous.is_empty() else previous,
                    reason="Recover guest access",
                )
            except discord.HTTPException:
                log.exception("Could not recover guest access in ticket %s", channel.id)
            raise

    @staticmethod
    async def restore_overwrites(channel, before):
        try:
            await channel.edit(
                overwrites=before, reason="Recover ticket access after a database error"
            )
        except discord.HTTPException:
            log.exception("Could not recover access in ticket %s", channel.id)

    async def notify_close(self, guild, row, reason):
        try:
            user = guild.get_member(row["opener_id"]) or await self.bot.fetch_user(
                row["opener_id"]
            )
            text = f"Your {KINDS[row['kind']]} ticket #{row['id']} in {safe_text(guild.name, 100)} was closed."
            await user.send(
                f"{text}\n{safe_text(reason)}" if reason else text,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            return "Ticket closed. The opener could not be reached by DM; the ticket remains visible to them."
        return "Ticket closed. The opener was notified by DM."

    @ticket.command(
        name="transcript", description="Export a ticket transcript privately."
    )
    async def transcript(self, ctx):
        guild, actor, _ = await require(ctx)
        await ctx.defer(ephemeral=True)

        async def send(message, *, file):
            if ctx.interaction:
                await respond(ctx, message, file=file)
                return
            try:
                await actor.send(message, file=file)
            except discord.Forbidden as error:
                raise UserError(
                    "I could not DM the transcript. Try the slash command for a private response."
                ) from error
            await respond(ctx, "Transcript sent by DM.")

        await self.deliver_transcript(guild, actor, ctx.channel, send)

    async def deliver_transcript(self, guild, actor, channel, send):
        row = await self.current_ticket(guild, actor, channel)
        require_permissions(guild.me, ("view_channel", "read_message_history"), channel)
        output, count, capped = await self.build_transcript(channel, row)
        attachment = discord.File(output, filename=f"ticket-{row['id']}.txt")
        message = f"Transcript contains {count} message(s)." + (
            " The transcript limit was reached." if capped else ""
        )
        try:
            await send(message, file=attachment)
        finally:
            attachment.close()
            output.close()
        await ticket_event(self.bot.db, row["id"], actor.id, "transcript", str(count))

    def format_message(self, message):
        timestamp = message.created_at.astimezone(self.bot.settings.timezone).isoformat(
            timespec="seconds"
        )
        attachments = "\n".join(
            f"  Attachment: {item.url}" for item in message.attachments
        )
        embeds = "\n".join(
            f"  Embed: {embed.title or ''}\n{embed.description or ''}".strip()
            for embed in message.embeds
        )
        return "\n".join(
            part
            for part in (
                f"[{timestamp}] {message.author} ({message.author.id}): {message.content}",
                attachments,
                embeds,
            )
            if part
        )

    async def build_transcript(self, channel, row):
        header = f"Cosmic ki baddie · Ticket #{row['id']} · {KINDS[row['kind']]}\n\n".encode()
        lines = []
        size = len(header)
        capped = False
        async for message in channel.history(limit=TRANSCRIPT_LINES + 1):
            text = (self.format_message(message) + "\n").encode(
                "utf-8", errors="replace"
            )
            if len(lines) >= TRANSCRIPT_LINES or size + len(text) > TRANSCRIPT_BYTES:
                capped = True
                break
            lines.append(text)
            size += len(text)
        return io.BytesIO(header + b"".join(reversed(lines))), len(lines), capped

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        if not self.bot.can_dispatch():
            return
        db = self.bot.db
        async with self.lock_for(channel.guild.id), db.transaction() as conn:
            async with conn.execute(
                "UPDATE tickets SET status='deleted', closed_at=COALESCE(closed_at,strftime('%Y-%m-%dT%H:%M:%fZ','now')) "
                "WHERE channel_id=? AND status!='deleted' RETURNING id",
                (channel.id,),
            ) as cursor:
                row = await cursor.fetchone()
            if row:
                await ticket_event(conn, row["id"], None, "channel_deleted")


async def setup(bot):
    await bot.add_cog(Tickets(bot))
