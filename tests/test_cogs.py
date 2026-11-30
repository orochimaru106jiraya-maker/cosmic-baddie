import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import discord
from discord import app_commands

from bot import CosmicBot
from cogs.automation import Automation, set_log_channel
from cogs.autoroles import is_staff_role, safe_default_role
from cogs.dashboard import DashboardView
from cogs.embeds import render
from cogs.moderation import purge_messages
from cogs.permissions import permission_difference, permission_lines, select_permissions
from cogs.roles import color_hex, role_name
from cogs.tickets import Tickets, access
from database.manager import Database
from utils.audit import publish
from utils.checks import UserError, has_scope


class CogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.directory.name) / "test.db")
        await self.db.__aenter__()
        self.addCleanup(self.directory.cleanup)
        self.addAsyncCleanup(self.db.__aexit__)

    async def test_hybrid_registration_and_persistent_ticket_views(self):
        settings = SimpleNamespace(prefix="!", timezone=ZoneInfo("Asia/Kolkata"))
        async with CosmicBot(settings, self.db) as bot:
            await bot.load_cogs()
            self.assertEqual(len(bot.cogs), 9)
            prefix = {command.qualified_name for command in bot.walk_commands()}
            slash = {
                command.qualified_name
                for command in bot.tree.walk_commands()
                if not isinstance(command, app_commands.Group)
            }
            self.assertEqual(len(slash), 69)
            self.assertTrue(
                {"ticket rename", "ticket controls", "ticket form", "ticket info"}
                <= slash & prefix
            )
            self.assertEqual(
                prefix - slash,
                {
                    "help",
                    "purge",
                    "autorole",
                    "automation",
                    "role",
                    "ticket",
                    "embed",
                    "permissions",
                    "staff",
                },
            )
            self.assertEqual(
                slash - prefix, {"purge all", "autorole status", "automation status"}
            )
            self.assertEqual(len(bot.persistent_views), 3)
            ids = {
                item.custom_id
                for view in bot.persistent_views
                for item in view.children
            }
            self.assertIn("cosmic:ticket:close", ids)
            self.assertIn("cosmic:ticket:reopen", ids)
            self.assertIn("cosmic:ticket:new:complaint", ids)
            self.assertIn("cosmic:ticket:panel:kind", ids)
            self.assertIn("cosmic:ticket:transcript", ids)
            payload = [command.to_dict(bot.tree) for command in bot.tree.get_commands()]
            self.assertTrue(all(command["description"] for command in payload))

    async def test_purge_bulk_and_single_delete_for_old_messages(self):
        now = discord.utils.utcnow()

        def message(age_days):
            return SimpleNamespace(
                id=discord.utils.time_snowflake(now - timedelta(days=age_days)),
                delete=AsyncMock(),
            )

        recent = [message(1), message(2)]
        old = message(20)
        skip = message(21)

        async def history(**_):
            for item in (*recent, old, skip):
                yield item

        channel = SimpleNamespace(id=77, history=history, delete_messages=AsyncMock())
        self.assertEqual(
            await purge_messages(channel, 4, None, lambda msg: msg is not skip),
            (3, 3, False),
        )
        channel.delete_messages.assert_awaited_once_with(recent)
        old.delete.assert_awaited_once()
        for item in [*recent, skip]:
            item.delete.assert_not_called()

    async def test_staff_scopes_are_per_guild_and_require_matching_role(self):
        guild = SimpleNamespace(id=12)
        role = SimpleNamespace(id=55)
        member = SimpleNamespace(
            guild=guild, guild_permissions=discord.Permissions.none(), roles=[role]
        )
        self.assertTrue(await has_scope(self.db, member, "roles"))
        await self.db.execute("INSERT INTO guild_settings VALUES (12,1)")
        await self.db.execute("INSERT INTO staff_configuration VALUES (13,55,'roles')")
        self.assertFalse(await has_scope(self.db, member, "roles"))
        await self.db.execute(
            "INSERT INTO staff_configuration VALUES (12,55,'roles,embeds')"
        )
        self.assertTrue(await has_scope(self.db, member, "roles"))
        self.assertFalse(await has_scope(self.db, member, "moderation"))

    async def test_auto_roles_reject_privileged_and_old_ticket_staff_roles(self):
        role = SimpleNamespace(
            is_default=lambda: False,
            managed=False,
            permissions=discord.Permissions(send_messages=True),
        )
        self.assertTrue(safe_default_role(role))
        role.permissions.manage_webhooks = True
        self.assertFalse(safe_default_role(role))
        await self.db.execute(
            "INSERT INTO tickets (guild_id,channel_id,opener_id,kind,staff_role_id,status) VALUES (1,2,3,'general',4,'closed')",
        )
        self.assertIsNotNone(await is_staff_role(self.db, 1, 4))
        self.assertIsNone(await is_staff_role(self.db, 2, 4))

    async def test_ticket_access_change_preserves_unrelated_overrides(self):
        await self.db.execute(
            "INSERT INTO tickets (guild_id,channel_id,opener_id,kind,staff_role_id,status) VALUES (1,2,3,'general',4,'open')",
        )
        row = await self.db.fetchone("SELECT * FROM tickets")
        member = discord.Object(id=3, type=discord.Member)
        role = discord.Object(id=4, type=discord.Role)
        opener = access(True)
        opener.add_reactions = False
        staff = access(True)
        guild = SimpleNamespace(id=1, get_member=lambda _: None)
        guild.me = SimpleNamespace(guild=guild, id=10)
        actor = SimpleNamespace(id=3)
        channel = SimpleNamespace(
            id=2,
            overwrites={member: opener, role: staff},
            permissions_for=lambda _: discord.Permissions.all(),
            edit=AsyncMock(),
        )
        cog = Tickets(SimpleNamespace(db=self.db))
        await cog.set_status(guild, actor, channel, row, False, "Resolved")
        overrides = channel.edit.call_args.kwargs["overwrites"]
        self.assertFalse(overrides[member].send_messages)
        self.assertFalse(overrides[member].add_reactions)
        self.assertTrue(overrides[role].send_messages)
        self.assertTrue(opener.send_messages)
        self.assertEqual(
            (await self.db.fetchone("SELECT status FROM tickets"))[0], "closed"
        )
        self.assertEqual(
            (await self.db.fetchone("SELECT action FROM ticket_events"))[0], "close"
        )

    def ticket_context(self):
        guild = SimpleNamespace(id=1, name="Test")
        bot_member = Mock(spec=discord.Member, guild=guild, id=10)
        bot_member.guild_permissions = discord.Permissions.all()
        opener = Mock(spec=discord.Member, id=3, guild=guild)
        opener.guild_permissions = discord.Permissions.none()
        opener.mention = "<@3>"
        opener.roles = []
        opener.send = AsyncMock()
        staff_role = Mock(spec=discord.Role, id=4)
        staff_role.is_default.return_value = False
        guild.me = bot_member
        guild.default_role = discord.Object(id=guild.id)
        guild.get_member = lambda user_id: opener if user_id == opener.id else None
        guild.get_role = lambda role_id: (
            staff_role if role_id == staff_role.id else None
        )
        channel = Mock(spec=discord.TextChannel, id=2, guild=guild)
        channel.name = "ticket-general-3"
        channel.mention = "<#2>"
        channel.permissions_for.return_value = discord.Permissions.all()
        channel.overwrites = {
            discord.Object(id=opener.id, type=discord.Member): access(True)
        }
        channel.edit = AsyncMock()
        channel.send = AsyncMock()
        category = Mock(spec=discord.CategoryChannel, id=5, guild=guild)
        category.permissions_for.return_value = discord.Permissions.all()
        guild.get_channel = lambda channel_id: (
            category if channel_id == category.id else channel
        )
        guild.fetch_channel = AsyncMock(return_value=channel)
        guild.create_text_channel = AsyncMock(return_value=channel)
        bot = SimpleNamespace(db=self.db, can_dispatch=lambda: True)
        ctx = SimpleNamespace(
            bot=bot,
            guild=guild,
            author=opener,
            channel=channel,
            interaction=None,
            defer=AsyncMock(),
            send=AsyncMock(),
        )
        return Tickets(bot), ctx, staff_role

    async def test_ticket_create_posts_visible_close_button(self):
        cog, ctx, _ = self.ticket_context()
        await self.db.execute(
            "INSERT INTO ticket_settings (guild_id, kind, category_id, staff_role_id) VALUES (1, '', 5, 4)"
        )
        await Tickets.create.callback(cog, ctx, "general")
        post = ctx.channel.send.await_args
        self.assertIn("General Help", post.args[0])
        self.assertNotIn("embed", post.kwargs)
        view = post.kwargs["view"]
        self.assertTrue(view.is_persistent())
        self.assertIn("Close", [button.label for button in view.children])
        self.assertIn("The Close button is in the ticket", ctx.send.await_args.args[0])

    async def test_ticket_create_reports_failed_controls_and_keeps_ticket(self):
        cog, ctx, _ = self.ticket_context()
        await self.db.execute(
            "INSERT INTO ticket_settings (guild_id, kind, category_id, staff_role_id) VALUES (1, '', 5, 4)"
        )
        ctx.channel.send.side_effect = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "Missing Permissions"
        )
        with self.assertLogs("cogs.tickets", level="ERROR"):
            result = await cog.open_ticket(ctx.guild, ctx.author, "general")
        self.assertIn("/ticket controls", result)
        self.assertIn("/ticket close", result)
        self.assertEqual(
            (await self.db.fetchone("SELECT status FROM tickets WHERE channel_id=2"))[
                0
            ],
            "open",
        )

    async def test_support_panel_opens_custom_intake_and_keeps_answers_in_ticket(self):
        cog, ctx, _ = self.ticket_context()
        await self.db.execute(
            "INSERT INTO ticket_settings (guild_id, kind, category_id, staff_role_id) VALUES (1, '', 5, 4)"
        )
        ctx.author.guild_permissions.administrator = True
        await Tickets.form.callback(cog, ctx, "general", prompt="What did you try?")
        await Tickets.post_panel.callback(
            cog, ctx, ctx.channel, title="Community Support"
        )
        panel = ctx.channel.send.await_args
        self.assertEqual(panel.kwargs["embed"].title, "Community Support")
        select = panel.kwargs["view"].children[0]
        self.assertEqual(select.options[0].value, "general")
        select._values = ["general"]
        interaction = SimpleNamespace(
            guild=ctx.guild,
            user=ctx.author,
            channel=ctx.channel,
            response=SimpleNamespace(
                send_modal=AsyncMock(), defer=AsyncMock(), is_done=lambda: True
            ),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        await select.callback(interaction)
        form = interaction.response.send_modal.await_args.args[0]
        self.assertEqual(form.to_components()[1]["label"], "What did you try?")
        ctx.guild.create_text_channel.assert_not_awaited()
        form.subject._value = "Help with a role"
        form.details._value = "I tried the role menu."
        await form.on_submit(interaction)
        row = await self.db.fetchone("SELECT subject, intake_details FROM tickets")
        self.assertEqual(tuple(row), ("Help with a role", "I tried the role menu."))
        self.assertIn("I tried the role menu.", ctx.channel.send.await_args.args[0])
        self.assertNotIn(
            "I tried the role menu.", interaction.followup.send.await_args.args[0]
        )

    async def test_reposted_close_button_closes_an_existing_ticket(self):
        cog, ctx, _ = self.ticket_context()
        await self.db.execute(
            "INSERT INTO tickets (guild_id,channel_id,opener_id,kind,staff_role_id,status) VALUES (1,2,3,'general',4,'open')"
        )
        await Tickets.post_controls.callback(cog, ctx)
        view = ctx.channel.send.await_args.kwargs["view"]
        close = next(button for button in view.children if button.label == "Close")
        interaction = SimpleNamespace(
            guild=ctx.guild,
            user=ctx.author,
            channel=ctx.channel,
            response=SimpleNamespace(
                send_modal=AsyncMock(), defer=AsyncMock(), is_done=lambda: True
            ),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        await close.callback(interaction)
        self.assertEqual(
            (await self.db.fetchone("SELECT status FROM tickets WHERE channel_id=2"))[
                0
            ],
            "open",
        )
        modal = interaction.response.send_modal.await_args.args[0]
        modal.reason._value = "Resolved"
        await modal.on_submit(interaction)
        self.assertIn("Ticket closed", interaction.followup.send.await_args.args[0])
        self.assertEqual(
            (await self.db.fetchone("SELECT status FROM tickets WHERE channel_id=2"))[
                0
            ],
            "closed",
        )
        ctx.author.send.assert_awaited_once()

    async def test_ticket_transcript_button_sends_a_private_attachment(self):
        cog, ctx, _ = self.ticket_context()
        await self.db.execute(
            "INSERT INTO tickets (guild_id,channel_id,opener_id,kind,staff_role_id,status) VALUES (1,2,3,'general',4,'open')"
        )

        async def history(**_):
            for item in ():
                yield item

        ctx.channel.history = history
        interaction = SimpleNamespace(
            guild=ctx.guild,
            user=ctx.author,
            channel=ctx.channel,
            response=SimpleNamespace(defer=AsyncMock(), is_done=lambda: True),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        button = next(
            item for item in cog.controls.children if item.label == "Transcript"
        )
        await button.callback(interaction)
        reply = interaction.followup.send.await_args
        self.assertTrue(reply.kwargs["ephemeral"])
        self.assertEqual(reply.kwargs["file"].filename, "ticket-1.txt")
        ctx.channel.send.assert_not_awaited()
        self.assertEqual(
            (await self.db.fetchone("SELECT action FROM ticket_events"))[0],
            "transcript",
        )

    async def test_ticket_rename_checks_staff_and_records_change(self):
        cog, ctx, role = self.ticket_context()
        await self.db.execute(
            "INSERT INTO tickets (guild_id,channel_id,opener_id,kind,staff_role_id,status) VALUES (1,2,3,'general',4,'open')"
        )
        with self.assertRaisesRegex(UserError, "authorized ticket staff"):
            await Tickets.rename.callback(cog, ctx, name="Server Help")
        ctx.channel.edit.assert_not_awaited()

        ctx.author.roles = [role]
        with self.assertRaisesRegex(UserError, "letters"):
            await Tickets.rename.callback(cog, ctx, name="###")
        ctx.channel.edit.assert_not_awaited()

        await Tickets.rename.callback(cog, ctx, name="  Server Help  ")
        self.assertEqual(ctx.channel.edit.await_args.kwargs["name"], "server-help")
        self.assertEqual(
            (
                await self.db.fetchone(
                    "SELECT details FROM ticket_events WHERE action='rename'"
                )
            )[0],
            "ticket-general-3 → server-help",
        )

    async def test_automation_routing_and_pause(self):
        guild = SimpleNamespace(id=13)
        guild.me = SimpleNamespace(guild=guild, id=5)
        actor = SimpleNamespace(id=6)
        channel = Mock(spec=discord.TextChannel)
        channel.id = 99
        channel.guild = guild
        channel.permissions_for.return_value = discord.Permissions.all()
        channel.send = AsyncMock()
        guild.get_channel = lambda _: channel
        await set_log_channel(self.db, guild, actor, "messages", channel)
        await publish(self.db, guild, "messages", "Edited", "Message ID 100")
        channel.send.assert_awaited_once()
        cog = Automation(SimpleNamespace(db=self.db))
        await cog.set_state(guild, actor, False)
        await publish(self.db, guild, "messages", "Edited", "Message ID 101")
        self.assertEqual(channel.send.await_count, 1)
        self.assertIn("Paused", await cog.status_text(guild.id))

    async def test_dashboard_views_have_independent_navigation(self):
        first = DashboardView(None, 10, 20)
        second = DashboardView(None, 10, 21)
        first.set_page("Logging")
        self.assertFalse(first.back.disabled)
        self.assertFalse(first.log_channel.disabled)
        self.assertTrue(second.back.disabled)
        self.assertTrue(second.log_channel.disabled)
        self.assertTrue(any(option.default for option in first.section.options))
        self.assertFalse(any(option.default for option in second.section.options))


class ValidationTests(unittest.TestCase):
    def test_role_definition_and_permission_comparison(self):
        self.assertEqual(color_hex("#8b5CF6"), 0x8B5CF6)
        self.assertEqual(role_name(" Helper "), "Helper")
        with self.assertRaises(UserError):
            role_name("@everyone")
        first = select_permissions("manage_roles, send_messages")
        second = select_permissions("send_messages, kick_members")
        left, right = permission_difference(first, second)
        self.assertTrue(left.manage_roles and right.kick_members)
        self.assertFalse(left.send_messages or right.send_messages)
        self.assertIn("⚠️ Manage Roles", permission_lines(first))
        with self.assertRaises(UserError):
            select_permissions("not_a_discord_permission")

    def test_embed_payload_and_limits(self):
        embed = render(
            {
                "title": "Status",
                "description": "Ready",
                "timestamp": "2026-11-30T10:30:00+05:30",
                "fields": [{"name": "First", "value": "Yes", "inline": True}],
                "author": {"name": "Staff", "icon_url": "https://example.com/icon.png"},
                "thumbnail": "https://example.com/small.png",
                "image": "https://example.com/large.png",
            }
        )
        self.assertEqual(embed.footer.text, "Cosmic ki baddie")
        self.assertTrue(embed.fields[0].inline)
        self.assertIsNotNone(embed.timestamp)
        for data in (
            {"title": "Invalid", "image": "file:///etc/passwd"},
            {"title": "Invalid", "timestamp": "2026-11-30T10:30:00"},
            {
                "title": "x" * 256,
                "description": "x" * 4096,
                "footer": {"text": "x" * 2048},
            },
        ):
            with self.subTest(data=tuple(data)), self.assertRaises(UserError):
                render(data)
