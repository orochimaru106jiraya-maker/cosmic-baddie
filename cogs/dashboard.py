"""Administrator dashboard backed by the same persistent configuration as commands."""

import discord
from discord.ext import commands

from cogs.automation import set_log_channel
from utils.checks import UserError, require, require_permissions, snowflake
from utils.ui import (
    SafeView,
    card,
    error_message,
    interaction_reply,
    respond,
    safe_text,
)

SECTIONS = (
    "Moderation",
    "Auto Roles",
    "Tickets",
    "Embeds",
    "Automation",
    "Role Management",
    "Staff Management",
    "Logging",
    "Bot Settings",
)


class LogEditor(discord.ui.Modal, title="Set a logging channel"):
    category = discord.ui.TextInput(
        label="Logging category", placeholder="For example, moderation", max_length=15
    )
    channel_id = discord.ui.TextInput(
        label="Text channel ID",
        placeholder="Copy the channel ID from Discord",
        max_length=20,
    )

    def __init__(self, dashboard):
        super().__init__(timeout=180)
        self.dashboard = dashboard

    async def on_submit(self, interaction):
        actor = self.dashboard.authorize(interaction)
        guild = interaction.guild
        channel = guild.get_channel(snowflake(self.channel_id.value.strip()))
        if not isinstance(channel, discord.TextChannel):
            raise UserError("No text channel with that ID exists in this server.")
        category = self.category.value.strip().lower()
        await interaction.response.defer(ephemeral=True, thinking=True)
        await set_log_channel(
            self.dashboard.cog.bot.db, guild, actor, category, channel
        )
        await interaction_reply(
            interaction,
            f"`{category}` logs now go to {channel.mention}. Reopen Logging to refresh the dashboard.",
        )

    async def on_error(self, interaction, error):
        message = error_message(error)
        if message:
            try:
                await interaction_reply(interaction, message)
            except discord.HTTPException:
                pass


class DashboardView(SafeView):
    def __init__(self, cog, guild_id, owner_id):
        super().__init__(timeout=180)
        self.cog = cog
        self.guild_id = guild_id
        self.owner_id = owner_id
        self.message = None
        self.set_page(None)

    def authorize(self, interaction):
        if not self.cog.bot.can_dispatch():
            raise UserError(
                "The bot is shutting down. Reopen this dashboard after it restarts."
            )
        if (
            interaction.guild_id != self.guild_id
            or interaction.user.id != self.owner_id
            or not isinstance(interaction.user, discord.Member)
        ):
            raise UserError("Open your own dashboard to use these controls.")
        member = interaction.guild.get_member(self.owner_id) or interaction.user
        require_permissions(member, ("administrator",))
        return member

    async def interaction_check(self, interaction):
        self.authorize(interaction)
        return True

    def set_page(self, section):
        self.back.disabled = section is None
        self.log_channel.disabled = section != "Logging"
        for option in self.section.options:
            option.default = option.value == section

    @discord.ui.select(
        placeholder="Choose a section",
        options=[discord.SelectOption(label=label, value=label) for label in SECTIONS],
    )
    async def section(self, interaction, select):
        section = select.values[0]
        await interaction.response.defer()
        self.set_page(section)
        await interaction.edit_original_response(
            embed=await self.cog.page(interaction.guild, section), view=self
        )

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary, row=1)
    async def back(self, interaction, _):
        self.set_page(None)
        await interaction.response.edit_message(embed=self.cog.home(), view=self)

    @discord.ui.button(
        label="Set log channel", style=discord.ButtonStyle.primary, row=1
    )
    async def log_channel(self, interaction, _):
        await interaction.response.send_modal(LogEditor(self))

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


class Dashboard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(description="Open the server administration dashboard.")
    async def dashboard(self, ctx):
        guild, actor, _ = await require(ctx, ("administrator",))
        view = DashboardView(self, guild.id, actor.id)
        view.message = await respond(ctx, embed=self.home(), view=view)

    @staticmethod
    def home():
        return card(
            "Cosmic ki baddie",
            "Choose a section to review or update this server’s configuration.",
        )

    async def page(self, guild, section):
        db = self.bot.db
        guild_key = (guild.id,)
        if section in {"Logging", "Automation"}:
            cog = self.bot.get_cog("Automation")
            description = await cog.status_text(guild.id)
            if section == "Automation":
                description += "\n\nUse `/automation enable` or `/automation disable` to control event posts."
        elif section == "Moderation":
            actions = (
                await db.fetchone(
                    "SELECT COUNT(*) FROM moderation_history WHERE guild_id=?",
                    guild_key,
                )
            )[0]
            warnings = (
                await db.fetchone(
                    "SELECT COUNT(*) FROM warnings WHERE guild_id=?", guild_key
                )
            )[0]
            description = f"**Active warnings** {warnings}\n**Recorded staff actions** {actions}\n\nReview recent actions with `/staff history`."
        elif section == "Auto Roles":
            roles = (
                await db.fetchone(
                    "SELECT COUNT(*) FROM auto_roles WHERE guild_id=?", guild_key
                )
            )[0]
            enabled = await db.fetchone(
                "SELECT enabled FROM autorole_settings WHERE guild_id=?", guild_key
            )
            description = f"**Assignment** {'Enabled' if enabled and enabled[0] else 'Disabled'}\n**Default roles** {roles}\n\nUse `/autorole list` to see configured roles."
        elif section == "Tickets":
            configured = await db.fetchone(
                "SELECT category_id FROM ticket_settings WHERE guild_id=? AND kind=''",
                guild_key,
            )
            opened = (
                await db.fetchone(
                    "SELECT COUNT(*) FROM tickets WHERE guild_id=? AND status='open'",
                    guild_key,
                )
            )[0]
            name = f"<#{configured[0]}>" if configured else "Unconfigured"
            description = (
                f"**Default category** {name}\n**Open tickets** {opened}\n\n"
                "Use `/ticket setup` and `/ticket category` to route requests.\n"
                "Use `/ticket form` to set a category's intake question.\n"
                "Use `/ticket panel` to post the support dropdown."
            )
        elif section == "Embeds":
            count = (
                await db.fetchone(
                    "SELECT COUNT(*) FROM embed_templates WHERE guild_id=?", guild_key
                )
            )[0]
            description = f"**Saved templates** {count}\n\nUse `/embed create` to open the editor."
        elif section == "Staff Management":
            count = (
                await db.fetchone(
                    "SELECT COUNT(*) FROM staff_configuration WHERE guild_id=?",
                    guild_key,
                )
            )[0]
            mode = await db.fetchone(
                "SELECT staff_restricted FROM guild_settings WHERE guild_id=?",
                guild_key,
            )
            description = f"**Staff roles** {count}\n**Capability restrictions** {'Enabled' if mode and mode[0] else 'Disabled'}\n\nUse `/staff list` to review staff access."
        elif section == "Role Management":
            top = guild.me.top_role.mention if guild.me else "Unavailable"
            description = f"**Server roles** {len(guild.roles)}\n**Bot hierarchy limit** {top}\n\nUse `/role list` and `/permissions view` to inspect roles."
        else:
            settings = self.bot.settings
            description = (
                f"**Command prefix** {safe_text(settings.prefix)}\n**Timezone** {safe_text(str(settings.timezone))}\n"
                f"**Sync on startup** {'Enabled' if settings.sync_commands else 'Disabled'}"
            )
        return card(section, description)


async def setup(bot):
    await bot.add_cog(Dashboard(bot))
