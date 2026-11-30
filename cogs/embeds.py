"""Reusable embed templates, interactive editing, and validated Discord payloads."""

import json
import re
from datetime import datetime
from urllib.parse import urlsplit

import discord
from discord.ext import commands

from cogs.roles import color_hex
from utils.audit import audit
from utils.checks import UserError, has_scope, require, require_permissions
from utils.ui import FOOTER, SafeView, error_message, interaction_reply, respond

STAFF = ("manage_messages",)
DESTINATION_PERMISSIONS = ("view_channel", "send_messages", "embed_links")
KEYS = {
    "title",
    "description",
    "color",
    "author",
    "footer",
    "thumbnail",
    "image",
    "timestamp",
    "fields",
}


def template_name(name: str) -> str:
    name = name.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", name):
        raise UserError(
            "Use a template name of 1–40 letters, digits, underscores, or hyphens."
        )
    return name


def obj(value, allowed: set, label: str) -> dict:
    if not isinstance(value, dict) or set(value) - allowed:
        raise UserError(
            f"{label} contains an unsupported field or is not a JSON object."
        )
    return value


def text(value, limit: int, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise UserError(f"{label} must be text between 1 and {limit} characters.")
    return value


def url(value, label: str) -> str:
    value = text(value, 2048, label)
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not any(char.isspace() or ord(char) < 32 for char in value)
        ):
            return value
    except ValueError:
        pass
    raise UserError(f"{label} must be an HTTP or HTTPS URL.")


def render(payload: dict) -> discord.Embed:
    data = obj(payload, KEYS, "Embed")
    title = text(data["title"], 256, "Title") if "title" in data else None
    description = (
        text(data["description"], 4096, "Description")
        if "description" in data
        else None
    )
    color = data.get("color", "#8B5CF6")
    if not isinstance(color, str):
        raise UserError("Color must be a hex string such as #8B5CF6.")
    embed = discord.Embed(title=title, description=description, color=color_hex(color))
    if "author" in data:
        author = obj(data["author"], {"name", "url", "icon_url"}, "Author")
        embed.set_author(
            name=text(author.get("name"), 256, "Author name"),
            url=url(author["url"], "Author URL") if "url" in author else None,
            icon_url=url(author["icon_url"], "Author icon")
            if "icon_url" in author
            else None,
        )
    footer = obj(data.get("footer", {"text": FOOTER}), {"text", "icon_url"}, "Footer")
    embed.set_footer(
        text=text(footer.get("text"), 2048, "Footer text"),
        icon_url=url(footer["icon_url"], "Footer icon")
        if "icon_url" in footer
        else None,
    )
    if "thumbnail" in data:
        embed.set_thumbnail(url=url(data["thumbnail"], "Thumbnail"))
    if "image" in data:
        embed.set_image(url=url(data["image"], "Main image"))
    timestamp = data.get("timestamp", False)
    if timestamp is True:
        embed.timestamp = discord.utils.utcnow()
    elif timestamp is not False:
        try:
            instant = datetime.fromisoformat(timestamp)
            if instant.utcoffset() is None:
                raise ValueError("timezone required")
            embed.timestamp = instant
        except (TypeError, ValueError, OverflowError) as error:
            raise UserError(
                "Timestamp must be true, false, or ISO 8601 with a UTC offset."
            ) from error
    fields = data.get("fields", [])
    if not isinstance(fields, list) or len(fields) > 25:
        raise UserError("An embed can contain at most 25 fields.")
    for field in fields:
        field = obj(field, {"name", "value", "inline"}, "Embed field")
        inline = field.get("inline", False)
        if not isinstance(inline, bool):
            raise UserError("Field inline must be true or false.")
        embed.add_field(
            name=text(field.get("name"), 256, "Field name"),
            value=text(field.get("value"), 1024, "Field value"),
            inline=inline,
        )
    if (
        not any(
            key in data
            for key in ("title", "description", "author", "image", "thumbnail")
        )
        and not fields
    ):
        raise UserError("Add a title, description, author, image, thumbnail, or field.")
    if len(embed) > 6000:
        raise UserError(
            "The combined title, description, author, footer, and fields cannot exceed 6,000 characters."
        )
    return embed


class Builder(discord.ui.Modal, title="Edit embed template"):
    heading = discord.ui.TextInput(label="Embed title", required=False, max_length=256)
    description = discord.ui.TextInput(
        label="Description",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=4000,
    )
    color = discord.ui.TextInput(label="Hex color", required=False, max_length=7)
    options = discord.ui.TextInput(
        label="Additional fields and media (JSON)",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=4000,
    )

    def __init__(self, cog, guild_id, actor_id, name, original):
        super().__init__(timeout=240)
        self.cog = cog
        self.guild_id = guild_id
        self.actor_id = actor_id
        self.name = name
        self.original = original
        data = json.loads(original) if original else {}
        self.heading.default = data.get("title", "")
        self.description.default = data.get("description", "")[:4000]
        self.color.default = data.get("color", "#8B5CF6")
        advanced = {
            key: value
            for key, value in data.items()
            if key not in {"title", "description", "color"}
        }
        self.options.default = (
            json.dumps(advanced, ensure_ascii=False) if advanced else ""
        )
        if len(self.options.default) > 4000 or len(data.get("description", "")) > 4000:
            raise UserError(
                "This template exceeds Discord's modal limits. Edit it with a JSON attachment."
            )

    async def on_submit(self, interaction):
        actor = await self.cog.authorize_interaction(
            interaction, self.guild_id, self.actor_id
        )
        values = json.loads(self.options.value) if self.options.value.strip() else {}
        data = obj(
            values, KEYS - {"title", "description", "color"}, "Additional fields"
        )
        for key, item in (
            ("title", self.heading),
            ("description", self.description),
            ("color", self.color),
        ):
            if item.value.strip():
                data[key] = item.value
        preview = render(data)
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.cog.save(interaction.guild, actor, self.name, data, self.original)
        await interaction_reply(
            interaction, f"Saved template `{self.name}`.", embed=preview
        )

    async def on_error(self, interaction, error):
        message = (
            "Enter a valid JSON object in Additional fields and media."
            if isinstance(error, json.JSONDecodeError)
            else error_message(error)
        )
        if message:
            try:
                await interaction_reply(interaction, message)
            except discord.HTTPException:
                pass


class OpenBuilder(SafeView):
    def __init__(self, builder):
        super().__init__(timeout=90)
        self.builder = builder

    @discord.ui.button(label="Open embed editor", style=discord.ButtonStyle.primary)
    async def open_editor(self, interaction, _):
        await self.builder.cog.authorize_interaction(
            interaction, self.builder.guild_id, self.builder.actor_id
        )
        await interaction.response.send_modal(self.builder)
        self.stop()


class Embeds(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_group(
        description="Create and send reusable staff embed templates."
    )
    async def embed(self, ctx):
        await respond(
            ctx, "Use `embed create`, `embed edit`, `embed preview`, or `embed send`."
        )

    @embed.command(
        name="create",
        description="Create a reusable embed in a modal or from a JSON attachment.",
    )
    async def create(
        self, ctx, name: str, definition: discord.Attachment | None = None
    ):
        await self.editor(ctx, name, definition, editing=False)

    @embed.command(
        name="edit",
        description="Edit an existing embed in a modal or replace it from JSON.",
    )
    async def edit(self, ctx, name: str, definition: discord.Attachment | None = None):
        await self.editor(ctx, name, definition, editing=True)

    async def editor(self, ctx, name, definition, *, editing):
        guild, actor, _ = await require(ctx, STAFF, scope="embeds")
        name = template_name(name)
        row = await self.get(guild.id, name)
        if editing and row is None:
            raise UserError("That embed template does not exist.")
        if not editing and row is not None:
            raise UserError("That name is already in use. Use `embed edit`.")
        original = row["payload"] if row else None
        if definition:
            if definition.size > 65536:
                raise UserError("Upload a UTF-8 JSON file of 64 KiB or less.")
            await ctx.defer(ephemeral=True)
            try:
                data = json.loads((await definition.read()).decode("utf-8-sig"))
            except (UnicodeError, ValueError, RecursionError) as error:
                raise UserError("Upload a valid UTF-8 JSON object.") from error
            preview = render(data)
            await self.save(guild, actor, name, data, original)
            return await respond(ctx, f"Saved template `{name}`.", embed=preview)
        builder = Builder(self, guild.id, actor.id, name, original)
        if ctx.interaction:
            await ctx.interaction.response.send_modal(builder)
        else:
            await respond(
                ctx,
                "Open the embed editor to configure this template.",
                view=OpenBuilder(builder),
            )

    async def authorize_interaction(self, interaction, guild_id, actor_id):
        if not self.bot.can_dispatch():
            raise UserError("The bot is shutting down. Try again after it restarts.")
        if (
            interaction.guild_id != guild_id
            or interaction.user.id != actor_id
            or not isinstance(interaction.user, discord.Member)
        ):
            raise UserError("Only the staff member who opened this editor can use it.")
        actor = interaction.guild.get_member(actor_id) or interaction.user
        require_permissions(actor, STAFF)
        if not await has_scope(self.bot.db, actor, "embeds"):
            raise UserError(
                "Ask an administrator to enable the embed capability for your staff role."
            )
        return actor

    async def save(self, guild, actor, name, data, original):
        payload = json.dumps(
            data, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        db = self.bot.db
        if original is None:
            changed = await db.execute(
                "INSERT OR IGNORE INTO embed_templates VALUES (?, ?, ?)",
                (guild.id, name, payload),
            )
        else:
            changed = await db.execute(
                "UPDATE embed_templates SET payload=? WHERE guild_id=? AND name=? AND payload=?",
                (payload, guild.id, name, original),
            )
        if not changed:
            raise UserError(
                "This template changed while the editor was open. Reopen it and try again."
            )
        await audit(db, guild, "moderation", "embed_saved", actor, details=name)

    async def get(self, guild_id, name):
        return await self.bot.db.fetchone(
            "SELECT payload FROM embed_templates WHERE guild_id=? AND name=?",
            (guild_id, name),
        )

    async def saved_embed(self, guild_id, name):
        row = await self.get(guild_id, template_name(name))
        if not row:
            raise UserError("That embed template does not exist.")
        return render(json.loads(row["payload"]))

    @embed.command(name="preview", description="Preview a saved embed template.")
    async def preview(self, ctx, name: str):
        guild, _, _ = await require(ctx, STAFF, scope="embeds")
        await respond(ctx, embed=await self.saved_embed(guild.id, name))

    @embed.command(
        name="send", description="Post a saved template to a selected text channel."
    )
    async def send(self, ctx, name: str, channel: discord.TextChannel):
        guild, actor, _ = await require(
            ctx,
            (*STAFF, *DESTINATION_PERMISSIONS),
            DESTINATION_PERMISSIONS,
            channel=channel,
            scope="embeds",
        )
        await ctx.defer(ephemeral=True)
        await channel.send(
            embed=await self.saved_embed(guild.id, name),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await audit(
            self.bot.db,
            guild,
            "moderation",
            "embed_sent",
            actor,
            channel.id,
            details=template_name(name),
        )
        await respond(ctx, f"Posted the embed in {channel.mention}.")


async def setup(bot):
    await bot.add_cog(Embeds(bot))
