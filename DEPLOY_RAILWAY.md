# Deploy Cosmic ki baddie on Railway

## Create the worker

1. Extract the source archive and put the project files at the root of a GitHub repository. Include `main.py`, `requirements.txt`, `.python-version`, `railway.json`, and the `cogs`, `database`, and `utils` directories. Keep `.env`, tokens, and existing databases outside the repository.
2. In Railway, create a project and add a service from that GitHub repository. Use a single replica. Railpack reads `requirements.txt` and uses Python 3.12 from `.python-version`. The start command in `railway.json` is `python -u main.py`. This Gateway worker needs no public domain or HTTP healthcheck. [Railpack Python](https://railpack.com/languages/python/) · [Railway Config as Code](https://docs.railway.com/config-as-code)
3. Attach a persistent **Volume** to the worker service and set its mount path to `/data` before starting the bot. The database and SQLite sidecars stay on that volume. A custom path must be below the volume mount. For example, mount at `/state` and set `DATABASE_PATH=/state/cosmic.db`. A startup failure about the volume means the bot refused to create a database on unverified storage. [Using Railway volumes](https://docs.railway.com/volumes)
4. Set the service variables below, then deploy. When migrating from another host, set `DATABASE_MAINTENANCE=true` and follow the [migration guide](MIGRATION_BETWEEN_HOSTS.md) before turning on Discord login.

| Railway variable | Value |
| --- | --- |
| `DISCORD_TOKEN` | Your Discord bot token. Store it as a sealed variable if available. |
| `HOSTING_PLATFORM` | `auto` or `railway` |
| `DATABASE_PATH` | `/data/cosmic.db` |
| `DATABASE_REQUIRE_EXISTING` | `false` for a brand-new database. Change to `true` after you verify the database or restore a backup. |
| `DATABASE_MAINTENANCE` | `true` during an import. Use `false` for normal operation. |

## Check and restart

- Open the service’s active deployment and view the logs. Check for **Verified Railway volume mounted at /data**, a command sync message, and **Discord ready**.
- Verify storage before relying on it. Create a test configuration in Discord or run `python db_tool.py verify /data/cosmic.db` over Railway SSH. Restart the deployment, then confirm the same configuration is present. Set `DATABASE_REQUIRE_EXISTING=true` to detect a missing or misplaced file on later starts.
- Use **Restart** on the active deployment to restart the current build. Push and deploy a commit to rebuild and reinstall dependencies. The configuration retries failures up to ten times, sets overlap to zero, and gives the process 30 seconds between `SIGTERM` and forced termination. Railway attaches the volume to one deployment at a time, so restarts and redeploys can briefly take the bot offline. [Deployment actions](https://docs.railway.com/deployments/deployment-actions) · [Shutdown settings](https://docs.railway.com/deployments/deployment-teardown) · [Volume limits](https://docs.railway.com/volumes/reference)
- Keep one Discord worker for this token across all Railway services, environments, and external hosts.

## Back up and restore

With the service running, use `railway ssh` in a linked project and run the following commands inside the worker. Choose an unused dated filename.

```bash
python db_tool.py backup /data/backups/cosmic-2026-11-30.db
python db_tool.py verify /data/backups/cosmic-2026-11-30.db
```

Download the verified snapshot with Railway SSH/SFTP. Register an SSH key using `railway ssh`, and use the service instance ID as the SSH username for a private worker. Replace `SERVICE_INSTANCE_ID` with the value from Railway’s **Copy Service Instance ID** action.

```bash
scp SERVICE_INSTANCE_ID@ssh.railway.com:/data/backups/cosmic-2026-11-30.db ./cosmic-2026-11-30.db
```

Keep an off-host backup. Use the [migration guide](MIGRATION_BETWEEN_HOSTS.md) for restoration, including restoring to a fresh filename on the same Railway volume. [Railway SSH and file transfer](https://docs.railway.com/cli/ssh)
