# Cosmic ki baddie

Cosmic ki baddie is a Discord administration bot for Side Quest Studio. It uses discord.py, Python 3.12, and SQLite, with per-server configuration for moderation, default roles, tickets, embeds, staff access, and logging.

**Run only one active Cosmic ki baddie instance per Discord token.** Stop the old worker before starting a local copy, another service, a new host, or a second environment. Two workers can process the same Discord events and perform actions twice. The local lock protects one database path. Across hosts, follow the [migration guide](MIGRATION_BETWEEN_HOSTS.md).

## Run locally

Use Python 3.12 and create a virtual environment in the project directory.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

On Windows, activate with `.venv\Scripts\Activate.ps1` in PowerShell and copy the example file with `Copy-Item .env.example .env`. Set `DISCORD_TOKEN` in `.env`, or export it in your environment. Then run `python -u main.py`. Use a separate Discord application token for a test bot that will run alongside production.

## Set up the Discord application

1. Create an application in the Discord Developer Portal. On its **Bot** page, set the display name and copy the bot token to your host’s secret variables. Keep the token out of Git, uploads, and screenshots. The application expects to receive interactions via the Discord Gateway, so leave the interaction endpoint URL empty.
2. On the **Bot** page, enable **Server Members Intent** and **Message Content Intent**. Members Intent is used for automatic roles and member events. Message Content Intent enables the prefix commands and message-content filters.
3. Under **Installation**, enable **Guild Install** and use `bot` and `applications.commands` as install scopes. Install the application in Side Quest Studio. [Discord application setup](https://discord.com/developers/docs/quick-start/getting-started)
4. Grant the bot **View Channels**, **Send Messages**, **Embed Links**, **Attach Files**, and **Read Message History**. Enable **Send Messages in Threads** where staff will run purge in threads. Add **Manage Messages**, **Ban Members**, **Kick Members**, **Moderate Members**, **Manage Roles**, and **Manage Channels** for the corresponding features. Keep the bot role above roles it manages and members it moderates. Grant channel access in each relevant category, including your staff log channels.
5. Start the worker and check for **Synced … slash command groups** and **Discord ready**. Set `DISCORD_GUILD_ID` for guild-only testing, or leave it empty for global registration. Use `/dashboard` as a server administrator to review the first-run configuration.

Discord permissions and role hierarchy are checked at runtime. Administrators can additionally require configured staff capabilities for moderation, tickets, embeds, and role management. Start with `/staff add` and `/staff permissions`, then enable restrictions using `/staff setup`.

## Hosting

| Guide | Use it to |
| --- | --- |
| [DEPLOY_RAILWAY.md](DEPLOY_RAILWAY.md) | Deploy from GitHub as a single worker with the SQLite volume mounted under `/data`. |
| [DEPLOY_BOT_HOSTING.md](DEPLOY_BOT_HOSTING.md) | Upload the same project, set the entry file, and confirm storage retention. |
| [MIGRATION_BETWEEN_HOSTS.md](MIGRATION_BETWEEN_HOSTS.md) | Make and verify a SQLite backup, switch hosts, or restore to a fresh path. |

| Environment variable | Default and behavior |
| --- | --- |
| `DISCORD_TOKEN` | Required for Discord login. Supply it as a secret. |
| `HOSTING_PLATFORM` | `auto` detects Railway or common Bot-Hosting startup markers when available. `railway` and `bot-hosting` select host defaults and logging explicitly. |
| `DATABASE_PATH` | Railway defaults to `/data/cosmic.db`. Other environments default to project-relative `data/cosmic.db`. |
| `DATABASE_REQUIRE_EXISTING` | Defaults to `false` for first-time setup. Set `true` after verifying the first database or restoring a backup so a missing file stops boot. |
| `DATABASE_MAINTENANCE` | Defaults to `false`. When true, the worker waits for shutdown without opening the database or connecting to Discord. |
| `DATABASE_PERSISTENT` | Defaults to `false`. On Bot-Hosting.net or a local host, set true after checking the selected directory survives restarts. Railway volume validation uses the mount itself. |
| `COMMAND_PREFIX` | `!` |
| `BOT_TIMEZONE` | `Asia/Kolkata` for staff history and transcript timestamps. Database timestamps use UTC. |
| `LOG_LEVEL` | `INFO` |
| `SYNC_COMMANDS` | `true` |
| `DISCORD_GUILD_ID` | Empty for global registration. Set a test server ID for guild-only sync. |

Host-provided variables take precedence over the local `.env` file. A database path under temporary storage is rejected. On Railway, startup requires an actual mounted volume at the path reported by Railway. On other hosts, startup logs a warning until you attest that the directory persists. SQLite migrations commit transactionally and reject unfamiliar or newer database formats.

## Commands

Use the same command names with `!` for prefix commands. Quote prefix arguments with spaces where needed. Use `!help` to see detailed prefix usage. Slash replies are private where Discord supports ephemeral responses.

| Area | Slash commands |
| --- | --- |
| Moderation | `/ban`, `/unban`, `/kick`, `/timeout`, `/untimeout`, `/warn`, `/warnings`, `/clearwarnings`, `/lock`, `/unlock`, `/slowmode` |
| Purge | `/purge all`, `/purge user`, `/purge bots`, `/purge links`, `/purge embeds`, `/purge attachments`. Use `!purge <amount>` for the unfiltered prefix version. |
| Auto roles | `/autorole set`, `/autorole remove`, `/autorole list`, `/autorole toggle`, `/autorole status` |
| Tickets | `/ticket setup`, `/ticket category`, `/ticket panel`, `/ticket create`, `/ticket close`, `/ticket controls`, `/ticket rename`, `/ticket add`, `/ticket remove`, `/ticket claim`, `/ticket reopen`, `/ticket transcript`, `/ticket settings` |
| Embeds | `/embed create`, `/embed edit`, `/embed send`, `/embed preview` |
| Roles | `/role create`, `/role delete`, `/role add`, `/role remove`, `/role rename`, `/role color`, `/role info`, `/role list`, `/role position` |
| Permissions | `/permissions view`, `/permissions edit`, `/permissions preset`, `/permissions presets`, `/permissions apply`, `/permissions compare`, `/permissions dangerous` |
| Automation | `/automation setup`, `/automation logs`, `/automation status`, `/automation disable`, `/automation enable` |
| Staff | `/staff setup`, `/staff add`, `/staff remove`, `/staff list`, `/staff permissions`, `/staff history` |
| Dashboard | `/dashboard` |

The unqualified prefix commands `!autorole` and `!automation` display status. For a new server, use `/automation setup` to route each event category to a staff-only channel, `/autorole set` and `/autorole toggle` to configure default roles, and `/ticket setup` followed by `/ticket panel` to post the four ticket options.

Purge scans up to 100 messages immediately before the request. It uses bulk deletes for eligible messages and individual deletes for older ones. Channel locking saves and restores the `@everyone` Send Messages override. Existing role and member overrides and Discord Administrator can still allow some users to send.

Tickets use the configured staff role and explicit per-channel access. Closing freezes sending for the opener and guests and keeps the conversation available for review. The bot posts a close notice and attempts a DM. A transcript exports the latest 2,000 messages or 7 MiB, whichever comes first. Direct changes to Discord ticket permissions should be made with care, as they affect who can view the conversation.

The **Close** button is posted inside each new ticket channel. The opener or authorized staff can run `/ticket controls` inside an existing ticket to post a fresh set of buttons. Staff can run `/ticket rename` in the ticket to change its channel name. For example, entering `Server Help` as the name becomes `server-help`.

The embed modal accepts title, description, and hex color. Use its optional JSON field to provide author, footer, thumbnail, main image, timestamp, and fields. You can also attach a UTF-8 JSON file to `/embed create` or `/embed edit` to supply the entire definition. An example definition follows.

```json
{
  "title": "Staff notice",
  "description": "Review the moderation queue before the weekly handoff.",
  "color": "#8B5CF6",
  "author": {"name": "Side Quest Studio"},
  "footer": {"text": "Cosmic ki baddie"},
  "timestamp": true,
  "fields": [{"name": "Queue", "value": "General Help", "inline": true}]
}
```

`thumbnail` and `image` take HTTP or HTTPS URLs. Author supports `url` and `icon_url`, and footer supports `icon_url`. Timestamp accepts a boolean or an ISO 8601 string with an offset.

## Check the project

```bash
python -m pip check
python -m unittest discover -s tests -v
python -m compileall -q .
```

The offline suite loads the cogs, validates command registration, and uses a real SQLite database for migration, backup, and restore tests. Discord operations in the tests use local doubles. Before using the bot in production, run a smoke test with a separate bot token on a test server. Exercise a moderator with limited permissions, a ticket opener outside the staff role, and a worker restart on the selected host.
