import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from database.maintenance import instance_lock, snapshot, verify
from database.manager import MIGRATIONS, Database, DatabaseError


class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.path = self.directory / "cosmic.db"

    async def test_migration_and_restart_preserve_data(self):
        async with Database(self.path) as db:
            await db.execute("INSERT INTO guild_settings VALUES (?, ?)", (123, 1))
        async with Database(self.path, require_existing=True) as db:
            self.assertEqual(
                (await db.fetchone("SELECT * FROM guild_settings"))[:], (123, 1)
            )
            self.assertEqual(
                (await db.fetchone("PRAGMA user_version"))[0], len(MIGRATIONS)
            )

    async def test_failed_upgrade_rolls_back_ddl_and_version(self):
        async with Database(self.path) as db:
            await db.execute(
                "INSERT INTO warnings (guild_id,user_id,moderator_id,reason) VALUES (5,6,7,'keep')"
            )
        migration = self.directory / f"{len(MIGRATIONS) + 1:03d}_invalid.sql"
        migration.write_text(
            "CREATE TABLE should_rollback (id INTEGER);\nINSERT INTO unknown_table VALUES (1);\n"
        )
        with (
            patch("database.manager.MIGRATIONS", (*MIGRATIONS, migration)),
            self.assertRaises(sqlite3.OperationalError),
        ):
            async with Database(self.path):
                self.fail("Invalid migration succeeded")
        async with Database(self.path) as db:
            self.assertIsNone(
                await db.fetchone(
                    "SELECT 1 FROM sqlite_schema WHERE name='should_rollback'"
                )
            )
            self.assertEqual(
                (await db.fetchone("SELECT reason FROM warnings"))[0], "keep"
            )

    async def test_ticket_intake_migration_preserves_existing_ticket(self):
        with patch("database.manager.MIGRATIONS", MIGRATIONS[:1]):
            async with Database(self.path) as db:
                await db.execute(
                    "INSERT INTO tickets (guild_id,channel_id,opener_id,kind,staff_role_id,status) VALUES (1,2,3,'general',4,'open')"
                )
        async with Database(self.path, require_existing=True) as db:
            row = await db.fetchone(
                "SELECT opener_id, status, subject, intake_details FROM tickets WHERE channel_id=2"
            )
            self.assertEqual(tuple(row), (3, "open", None, None))
            await db.execute(
                "INSERT INTO ticket_forms VALUES (1, 'general', 'What happened?')"
            )

    async def test_failed_first_migration_leaves_no_half_initialized_database(self):
        migration = self.directory / "001_invalid.sql"
        migration.write_text(
            "CREATE TABLE incomplete (id INTEGER);\nINSERT INTO unknown_table VALUES (1);\n"
        )
        with (
            patch("database.manager.MIGRATIONS", (migration,)),
            self.assertRaises(sqlite3.OperationalError),
        ):
            async with Database(self.path):
                self.fail("Invalid first migration succeeded")
        self.assertFalse(self.path.exists())
        async with Database(self.path) as db:
            self.assertEqual(
                (await db.fetchone("PRAGMA user_version"))[0], len(MIGRATIONS)
            )

    async def test_live_wal_snapshot_transfer_and_non_overwrite_restore(self):
        backup = self.directory / "backup.db"
        restored = self.directory / "restored.db"
        async with Database(self.path) as db:
            await db.execute("INSERT INTO guild_settings VALUES (10, 1), (20, 0)")
            self.assertTrue(Path(f"{self.path}-wal").exists())
            self.assertEqual(
                await asyncio.to_thread(snapshot, self.path, backup), len(MIGRATIONS)
            )
            await db.execute("DELETE FROM guild_settings WHERE guild_id=10")
        self.assertFalse(Path(f"{backup}-wal").exists())
        self.assertEqual(verify(backup), len(MIGRATIONS))
        snapshot(backup, restored)
        with self.assertRaisesRegex(DatabaseError, "Refusing to overwrite"):
            snapshot(backup, restored)
        async with Database(restored, require_existing=True) as db:
            self.assertEqual(
                [
                    tuple(row)
                    for row in await db.fetchall(
                        "SELECT * FROM guild_settings ORDER BY guild_id"
                    )
                ],
                [(10, 1), (20, 0)],
            )

    async def test_concurrent_transactions_and_rollback(self):
        async with Database(self.path) as db:

            async def add(role):
                async with db.transaction() as conn:
                    await conn.execute("INSERT INTO auto_roles VALUES (1, ?)", (role,))
                    await asyncio.sleep(0)
                    if role == 7:
                        raise ValueError("rollback")

            results = await asyncio.gather(
                *(add(role) for role in range(20)), return_exceptions=True
            )
            rows = await db.fetchall("SELECT role_id FROM auto_roles")
            self.assertIsInstance(results[7], ValueError)
            self.assertEqual({row[0] for row in rows}, set(range(20)) - {7})

    async def test_required_missing_database_is_not_created(self):
        with self.assertRaisesRegex(DatabaseError, "Expected an existing database"):
            async with Database(self.path, require_existing=True):
                self.fail("Unexpected startup")
        self.assertFalse(self.path.exists())
        Path(f"{self.path}-wal").touch()
        with self.assertRaises(DatabaseError):
            async with Database(self.path):
                self.fail("Unexpected startup")
        self.assertFalse(self.path.exists())

    async def test_unrecognized_and_zero_byte_files_are_preserved(self):
        self.path.touch()
        with self.assertRaises(DatabaseError):
            async with Database(self.path):
                self.fail("Unexpected startup")
        self.assertEqual(self.path.stat().st_size, 0)
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE existing (name)")
            db.execute("INSERT INTO existing VALUES ('preserve')")
        payload = self.path.read_bytes()
        with self.assertRaisesRegex(DatabaseError, "left intact"):
            async with Database(self.path):
                self.fail("Unexpected startup")
        self.assertEqual(self.path.read_bytes(), payload)

    def test_process_lock_is_exclusive_and_released(self):
        with (
            instance_lock(self.path),
            self.assertRaises(DatabaseError),
            instance_lock(self.path),
        ):
            self.fail("The lock allowed a second worker")
        with instance_lock(self.path):
            self.assertTrue(self.path.with_name("cosmic.db.run-lock").is_file())
