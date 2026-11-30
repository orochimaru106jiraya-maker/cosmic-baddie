# Deploy Cosmic ki baddie on Bot-Hosting.net

## Upload and configure

1. Create a Python application deployment. Select Python 3.12 in the deployment runtime settings if offered. Upload the source archive using **Files** and extract it, upload the source using **SFTP**, or import the GitHub repository. Put `main.py`, `requirements.txt`, and the `cogs`, `database`, and `utils` directories at the deployment root. [Deployment setup](https://bot-hosting.net/docs/guides/set-up-a-deployment) · [SFTP guide](https://bot-hosting.net/docs/guides/connect-server-files-with-sftp)
2. In **Startup**, set **Entry File (STARTUP_FILE)** to `main.py`. Keep the platform’s standard Python start command so it can install `requirements.txt` on startup. If your panel uses a custom shell startup command, start the worker with `python -u main.py` after installing dependencies with `python -m pip install -r requirements.txt`.
3. Set the variables below in the deployment’s environment variable settings. Mark `DISCORD_TOKEN` as secret. On a legacy panel without custom variables, create a private `.env` next to `main.py` using `.env.example` as a template. Leave **Additional Python packages** empty if you are using the supplied dependency file. [Bot-Hosting.net Python hosting](https://bot-hosting.net/python-hosting)
4. Verify in the panel or with the provider that the selected deployment directory persists across stops, restarts, and code updates. Create `data/` in that directory or use the provider’s persistent directory and set an absolute `DATABASE_PATH`. Preserve the data directory during uploads and Git updates. When migrating, set `DATABASE_MAINTENANCE=true` before first startup and restore the database from the [migration guide](MIGRATION_BETWEEN_HOSTS.md).

| Variable | Value |
| --- | --- |
| `DISCORD_TOKEN` | Your Discord bot token |
| `HOSTING_PLATFORM` | `bot-hosting` to identify this host explicitly, or `auto` |
| `DATABASE_PATH` | `data/cosmic.db` relative to `main.py`, or a path in the persistent directory |
| `DATABASE_PERSISTENT` | `true` after the retention check |
| `DATABASE_REQUIRE_EXISTING` | `false` for a brand-new database, then `true` after boot verification or restoration |
| `DATABASE_MAINTENANCE` | `true` during import. Use `false` for normal operation. |

## Start, check, and restart

- Click **Start** in the panel and watch **Console**. First startup installs requirements. Look for the database path, slash command sync, and **Discord ready** messages.
- Configure one setting in a test server and use **Restart** in the panel. Confirm the setting survives. Then set `DATABASE_PERSISTENT=true` and `DATABASE_REQUIRE_EXISTING=true` and apply them with a restart.
- For dependency updates, upload the updated `requirements.txt` and restart so the default Python startup processes it. If using a custom start command with a separate shell, run `python -m pip install -r requirements.txt` there and then restart.
- Keep exactly one active worker with this Discord token. Use **Stop** before moving it to another host.

## Back up and restore

Use the deployment’s **Shell** if available. The following commands are relative to the project directory. Choose a fresh filename for each backup.

```bash
python db_tool.py backup backups/cosmic-2026-11-30.db
python db_tool.py verify backups/cosmic-2026-11-30.db
```

Download the verified snapshot with **Files** or **SFTP**. If you only have panel file access, stop the worker gracefully and wait for the shutdown log. Copy the database file after confirming no `-wal`, `-shm`, or `-journal` file remains beside it. Verify the copied file locally using the commands in the [migration guide](MIGRATION_BETWEEN_HOSTS.md). If sidecars remain after a crash, use a SQLite snapshot through the shell or seek host support before transferring the database. Keep an off-host copy independently of any panel backups. [Bot-Hosting.net storage and backups](https://bot-hosting.net/docs/guides/the-new-panel)
