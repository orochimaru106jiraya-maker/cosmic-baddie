import asyncio
import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import aiohttp

from config import ROOT, Settings
from hosting import ConfigurationError, Hosting, check_not_temporary
from main import connect, supervise


class HostingTests(unittest.TestCase):
    def test_auto_and_explicit_host_defaults(self):
        self.assertEqual(Hosting.from_env({}).platform, "local")
        self.assertEqual(
            Hosting.from_env({"STARTUP_FILE": "main.py"}).platform, "bot-hosting"
        )
        self.assertEqual(
            Hosting.from_env({"RAILWAY_DEPLOYMENT_ID": "id"}).platform, "railway"
        )
        bot = Hosting.from_env({"HOSTING_PLATFORM": "bot-hosting"})
        self.assertEqual(bot.database_path(ROOT, {}), ROOT / "data/cosmic.db")
        railway = Hosting.from_env({"HOSTING_PLATFORM": "railway"})
        self.assertEqual(railway.database_path(ROOT, {}), Path("/data/cosmic.db"))
        self.assertEqual(
            railway.database_path(ROOT, {"DATABASE_PATH": "backed-up/db.sqlite3"}),
            ROOT / "backed-up/db.sqlite3",
        )
        with self.assertRaises(ConfigurationError):
            Hosting.from_env({"HOSTING_PLATFORM": "unknown"})

    def test_railway_requires_a_real_volume_and_contained_database(self):
        host = Hosting.from_env({"RAILWAY_VOLUME_MOUNT_PATH": "/data"})
        with (
            patch("hosting.mounts", return_value=()),
            self.assertLogs("hosting", level="WARNING"),
            self.assertRaisesRegex(ConfigurationError, "Attach a Railway volume"),
        ):
            host.check_storage(Path("/data/cosmic.db"))
        with patch("hosting.mounts", return_value=[(Path("/data"), "ext4")]):
            host.check_storage(Path("/data/subdirectory/cosmic.db"))
            with (
                self.assertLogs("hosting", level="WARNING"),
                self.assertRaises(ConfigurationError),
            ):
                host.check_storage(Path("/app/cosmic.db"))

    def test_temporary_storage_warns_and_refuses(self):
        with (
            self.assertLogs("hosting", level="WARNING"),
            self.assertRaises(ConfigurationError),
        ):
            check_not_temporary(Path(tempfile.gettempdir()).resolve() / "cosmic.db")
        with (
            patch("hosting.mounts", return_value=[(Path("/cache"), "tmpfs")]),
            self.assertLogs("hosting", level="WARNING"),
            self.assertRaises(ConfigurationError),
        ):
            check_not_temporary(Path("/cache/cosmic.db"))

    def test_token_required_except_in_maintenance(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            self.assertRaisesRegex(ConfigurationError, "DISCORD_TOKEN"),
        ):
            Settings.from_env()
        with patch.dict(os.environ, {"DATABASE_MAINTENANCE": "true"}, clear=True):
            self.assertTrue(Settings.from_env().maintenance)

    @unittest.skipUnless(
        os.name == "posix", "SIGTERM subprocess smoke test is for POSIX"
    )
    def test_maintenance_starts_without_discord_or_a_database_and_stops_cleanly(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            path = Path(directory) / "cosmic.db"
            try:
                check_not_temporary(path.resolve())
            except ConfigurationError:
                self.skipTest("The extracted project is in a temporary directory.")
            env = dict(os.environ)
            env.pop("DISCORD_TOKEN", None)
            env.update(
                HOSTING_PLATFORM="bot-hosting",
                DATABASE_MAINTENANCE="true",
                DATABASE_PATH=str(path),
                LOG_LEVEL="INFO",
            )
            log = Path(directory) / "startup.log"
            with (
                log.open("w") as stream,
                subprocess.Popen(
                    [sys.executable, "-u", "main.py"],
                    cwd=ROOT,
                    env=env,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                ) as process,
            ):
                try:
                    deadline = time.monotonic() + 5
                    while process.poll() is None and time.monotonic() < deadline:
                        if "Discord login disabled" in log.read_text(encoding="utf-8"):
                            break
                        time.sleep(0.05)
                    self.assertIn(
                        "Discord login disabled", log.read_text(encoding="utf-8")
                    )
                    process.send_signal(signal.SIGTERM)
                    process.wait(timeout=5)
                    logs = log.read_text(encoding="utf-8")
                    self.assertEqual(process.returncode, 0, logs)
                    self.assertIn("shutdown complete", logs)
                    self.assertFalse(path.exists())
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=5)


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def test_transient_login_error_retries_then_enables_gateway_reconnect(self):
        bot = Mock()
        bot.login = AsyncMock(side_effect=[aiohttp.ClientConnectionError(), None])
        bot.http.close = AsyncMock()
        bot.connect = AsyncMock()
        with (
            patch("main.asyncio.sleep", new_callable=AsyncMock) as sleep,
            self.assertLogs("main", level="WARNING"),
        ):
            await connect(bot, "test-token")
        self.assertEqual(bot.login.await_count, 2)
        bot.http.close.assert_awaited_once()
        sleep.assert_awaited_once_with(2)
        bot.connect.assert_awaited_once_with(reconnect=True)

    async def test_shutdown_drains_before_closing_gateway(self):
        entered = asyncio.Event()
        stopped = asyncio.Event()
        calls = []

        @contextlib.asynccontextmanager
        async def client():
            try:
                yield
            finally:
                calls.append("closed")

        bot = client()
        bot.login = AsyncMock()

        async def gateway(*, reconnect):
            self.assertTrue(reconnect)
            entered.set()
            try:
                await asyncio.Future()
            finally:
                calls.append("gateway stopped")

        async def drain():
            calls.append("drained")

        bot.connect = gateway
        bot.drain = drain
        task = asyncio.create_task(supervise(bot, "test-token", stopped))
        await asyncio.wait_for(entered.wait(), 2)
        stopped.set()
        await asyncio.wait_for(task, 2)
        self.assertEqual(calls, ["drained", "gateway stopped", "closed"])
