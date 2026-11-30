# Migrate Cosmic ki baddie between hosts

The SQLite snapshot includes every guild’s settings, warnings, moderation history, templates, and ticket records. Keep the same Discord application and guilds so the existing Discord IDs and ticket buttons stay valid.

## 1. Prepare the destination

Upload the same release or a newer compatible release. Configure the persistent directory or Railway volume, set `DATABASE_REQUIRE_EXISTING=true`, and enable `DATABASE_MAINTENANCE=true`. Start the worker and check for **Database maintenance mode enabled**. The process stays available for shell or file transfers with Discord login disabled.

- Railway typically uses `DATABASE_PATH=/data/cosmic.db`. Use `railway ssh` and the transfer instructions in [DEPLOY_RAILWAY.md](DEPLOY_RAILWAY.md).
- Bot-Hosting.net typically uses `DATABASE_PATH=data/cosmic.db`. Use Shell and Files or SFTP as described in [DEPLOY_BOT_HOSTING.md](DEPLOY_BOT_HOSTING.md).

If there is already a database at the destination, back it up separately and choose a fresh location such as `/data/cosmic-restored.db` or `data/cosmic-restored.db`. Point `DATABASE_PATH` at the fresh location on the next start.

## 2. Stop Discord activity on the source and export

Stop the source worker and keep it stopped, or switch it to `DATABASE_MAINTENANCE=true` and wait for the old worker to exit. Disable any outside restart automation that could start the original worker during the move. On Railway, the maintenance deployment preserves SSH access to the attached volume. On Bot-Hosting.net, it can preserve shell access where supported.

From the source host’s shell, use `db_tool.py` to make a SQLite snapshot. The tool reads the configured database path and uses SQLite’s backup API to include committed writes in the WAL. Use an unused filename in persistent storage.

```bash
# Railway
python db_tool.py backup /data/cosmic-export.db
python db_tool.py verify /data/cosmic-export.db
```

```bash
# Bot-Hosting.net
python db_tool.py backup data/cosmic-export.db
python db_tool.py verify data/cosmic-export.db
```

Download the snapshot to your machine and preserve a local copy. If the source has file access only, use the stopped-file procedure in [DEPLOY_BOT_HOSTING.md](DEPLOY_BOT_HOSTING.md).

## 3. Restore and verify

Install the project dependencies locally if you want to verify the downloaded copy before uploading it.

```bash
python -m pip install -r requirements.txt
python db_tool.py verify ./cosmic-export.db
```

Upload the snapshot to a staging path on the destination, separate from the final live database. For a Railway destination, replacing `SERVICE_INSTANCE_ID` with the destination service instance ID, run the transfer from your machine.

```bash
scp ./cosmic-export.db SERVICE_INSTANCE_ID@ssh.railway.com:/data/cosmic-export.db
```

Inside the destination’s shell, verify, restore, and verify the result. Run the command for your host from the project directory. If you set a different `DATABASE_PATH`, adjust the final verification path accordingly.

```bash
# Railway
python db_tool.py verify /data/cosmic-export.db
python db_tool.py restore /data/cosmic-export.db
python db_tool.py verify /data/cosmic.db
```

```bash
# Bot-Hosting.net
python db_tool.py verify data/cosmic-export.db
python db_tool.py restore data/cosmic-export.db
python db_tool.py verify data/cosmic.db
```

Restore takes a process lock and requires an unused destination. You can override the destination explicitly, for example `python db_tool.py restore /data/cosmic-export.db --database /data/cosmic-restored.db`, and then set `DATABASE_PATH` to that file.

For a Bot-Hosting.net destination with file access only, run `python db_tool.py restore ./cosmic-export.db --database ./cosmic-restored.db` locally in a persistent directory. Verify the result. Upload `cosmic-restored.db` with the destination worker stopped and set `DATABASE_PATH=data/cosmic-restored.db`. Use a fresh filename and keep all existing files intact.

## 4. Start the destination and check the result

Confirm the source is offline in Discord, set `DATABASE_MAINTENANCE=false` at the destination, and keep `DATABASE_REQUIRE_EXISTING=true`. Configure the same bot token as a host secret and start the destination. Check the startup log for the expected path and Discord readiness. Use `/dashboard`, `/staff history`, and an existing ticket button to verify the restored data. Restart once and confirm the expected settings still appear.

If you need to switch back, stop the destination first. If the destination accepted changes, take a fresh snapshot there and restore to a new path on the prior host before returning to service. Keep both the original snapshot and the most recent verified backup.
