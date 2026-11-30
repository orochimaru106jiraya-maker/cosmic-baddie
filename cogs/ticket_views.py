"""Discord components for the Cosmic support panel and private ticket channels."""

import discord

from utils.checks import UserError
from utils.ui import SafeView, error_message, interaction_reply

KINDS = {
    "general": "General Help",
    "complaint": "File a Complaint",
    "staff": "Apply for Staff",
    "prize": "Claim Winning Prize",
}
KIND_HINTS = {
    "general": "Get help with the server.",
    "complaint": "Raise a concern with the support team.",
    "staff": "Ask about joining the team.",
    "prize": "Get help with a prize you've won.",
}


class TicketPanel(SafeView):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.select(
        custom_id="cosmic:ticket:panel:kind",
        placeholder="Choose a support category",
        options=[
            discord.SelectOption(label=label, value=kind, description=KIND_HINTS[kind])
            for kind, label in KINDS.items()
        ],
    )
    async def choose(self, interaction, select):
        await self.cog.begin_ticket(interaction, select.values[0])


class LegacyTicketPanel(SafeView):
    """Keep existing ticket creation messages usable across upgrades."""

    def __init__(self, cog):
        super().__init__(timeout=None)
        for kind, label in KINDS.items():
            button = discord.ui.Button(
                label=label, custom_id=f"cosmic:ticket:new:{kind}"
            )

            async def open_form(interaction, chosen_kind=kind):
                await cog.begin_ticket(interaction, chosen_kind)

            button.callback = open_form
            self.add_item(button)


class TicketModal(discord.ui.Modal):
    async def on_error(self, interaction, error):
        if message := error_message(error):
            try:
                await interaction_reply(interaction, message)
            except discord.HTTPException:
                pass


class TicketIntake(TicketModal):
    def __init__(self, cog, kind, prompt):
        super().__init__(title=KINDS[kind], timeout=600)
        self.cog = cog
        self.kind = kind
        self.subject = discord.ui.TextInput(min_length=3, max_length=80)
        self.details = discord.ui.TextInput(
            style=discord.TextStyle.paragraph,
            min_length=3,
            max_length=700,
        )
        self.add_item(discord.ui.Label(text="Subject", component=self.subject))
        self.add_item(
            discord.ui.Label(
                text=prompt,
                description="Keep passwords, login codes, and personal contact details out of your request.",
                component=self.details,
            )
        )

    async def on_submit(self, interaction):
        guild, opener = self.cog.component_member(interaction)
        subject = " ".join(self.subject.value.split())
        details = self.details.value.strip()
        if len(subject) < 3 or len(details) < 3:
            raise UserError("Enter a subject and a short description, then try again.")
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.cog.open_ticket(
            guild, opener, self.kind, subject=subject, details=details
        )
        await interaction_reply(interaction, result)


class CloseTicket(TicketModal, title="Close this ticket?"):
    def __init__(self, cog):
        super().__init__(timeout=300)
        self.cog = cog
        self.reason = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, required=False, max_length=300
        )
        self.add_item(
            discord.ui.Label(
                text="Reason for closing (optional)",
                description="Submitting closes the ticket. The opener can see this reason.",
                component=self.reason,
            )
        )

    async def on_submit(self, interaction):
        guild, member = self.cog.component_member(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.cog.update(
            guild,
            member,
            interaction.channel,
            "close",
            reason=self.reason.value.strip(),
        )
        await interaction_reply(interaction, result)


class TicketControls(SafeView):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Close", style=discord.ButtonStyle.danger, custom_id="cosmic:ticket:close"
    )
    async def close_ticket(self, interaction, _):
        guild, member = self.cog.component_member(interaction)
        row = await self.cog.current_ticket(guild, member, interaction.channel)
        if row["status"] != "open":
            raise UserError("This ticket is already closed.")
        await interaction.response.send_modal(CloseTicket(self.cog))

    @discord.ui.button(
        label="Claim",
        style=discord.ButtonStyle.primary,
        custom_id="cosmic:ticket:claim",
    )
    async def claim_ticket(self, interaction, _):
        await self.handle(interaction, "claim")

    @discord.ui.button(
        label="Reopen",
        style=discord.ButtonStyle.secondary,
        custom_id="cosmic:ticket:reopen",
    )
    async def reopen_ticket(self, interaction, _):
        await self.handle(interaction, "reopen")

    @discord.ui.button(
        label="Transcript",
        style=discord.ButtonStyle.secondary,
        custom_id="cosmic:ticket:transcript",
    )
    async def transcript(self, interaction, _):
        guild, member = self.cog.component_member(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog.deliver_transcript(
            guild,
            member,
            interaction.channel,
            lambda message, **kwargs: interaction_reply(interaction, message, **kwargs),
        )

    async def handle(self, interaction, action):
        guild, member = self.cog.component_member(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        result = await self.cog.update(guild, member, interaction.channel, action)
        await interaction_reply(interaction, result)
