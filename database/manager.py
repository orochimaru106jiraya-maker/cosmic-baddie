"""Async SQLite access and transactional, ordered migrations."""

import asyncio
import logging
import os
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

log = logging.getLogger(__name__)
APPLICATION_ID = 0x434B4244  # "CKBD"
MIGRATIONS = tuple(
    sorted(Path(__file__).with_name("migrations").glob("[0-9][0-9][0-9]_*.sql"))
)
SIDECARS = ("-wal", "-shm", "-journal")


class DatabaseError(RuntimeError):
    pass


def check_db_path(path: Path, require_existing: bool = False) -> None:
    if path.exists():
        if not path.is_file() or path.stat().st_size == 0:
            raise DatabaseError(
                f"Database is not a nonempty file: {path}. Inspect it before continuing."
            )
    elif require_existing or any(
        Path(f"{path}{suffix}").exists() for suffix in SIDECARS
    ):
        raise DatabaseError(
            f"Expected an existing database at {path}. Check storage or restore a backup."
        )


def migration_statements(path: Path):
    statement = ""
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""
    if statement.strip():
        raise DatabaseError(f"Unterminated statement in {path.name}.")


def install_database(staged: Path, destination: Path) -> None:
    """Publish a complete database atomically without replacing any file."""
    with staged.open("rb") as handle:
        os.fsync(handle.fileno())
    os.link(staged, destination)
    if os.name == "posix":
        directory_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)


class Database:
    def __init__(self, path: Path, require_existing: bool = False):
        self.path = path
        self.require_existing = require_existing
        self._connection: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    async def __aenter__(self):
        check_db_path(self.path, self.require_existing)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            log.info("Initializing a new database at %s", self.path)
            await self._initialize()
        self._connection = await self._connect(self.path)
        try:
            await self._migrate()
            async with self._connection.execute("PRAGMA journal_mode = WAL") as cursor:
                if (await cursor.fetchone())[0].lower() != "wal":
                    raise DatabaseError(
                        "SQLite could not enable write-ahead logging on this storage."
                    )
            await self._connection.execute("PRAGMA synchronous = FULL")
        except BaseException:
            await self._connection.close()
            self._connection = None
            raise
        return self

    @staticmethod
    async def _connect(path: Path) -> aiosqlite.Connection:
        conn = await aiosqlite.connect(
            f"{path.as_uri()}?mode=rw", uri=True, isolation_level=None, timeout=10
        )
        try:
            conn.row_factory = sqlite3.Row
            await conn.execute("PRAGMA foreign_keys = ON")
        except BaseException:
            await conn.close()
            raise
        return conn

    async def _initialize(self) -> None:
        fd, name = tempfile.mkstemp(
            dir=self.path.parent, prefix=".cosmic-initializing-"
        )
        os.close(fd)
        staged = Path(name)
        try:
            self._connection = await self._connect(staged)
            try:
                await self._migrate()
            finally:
                await self._connection.close()
                self._connection = None
            await asyncio.to_thread(install_database, staged, self.path)
        finally:
            staged.unlink(missing_ok=True)

    async def __aexit__(self, *_):
        async with self._lock:
            if self._connection:
                await self._connection.close()
                self._connection = None

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._connection is None:
            raise DatabaseError("The database connection is closed.")
        return self._connection

    @asynccontextmanager
    async def transaction(self):
        async with self._lock:
            conn = self.connection
            try:
                await conn.execute("BEGIN IMMEDIATE")
                yield conn
                await conn.commit()
            except BaseException:
                await conn.rollback()
                raise

    async def _migrate(self) -> None:
        if [int(path.name[:3]) for path in MIGRATIONS] != list(
            range(1, len(MIGRATIONS) + 1)
        ) or not MIGRATIONS:
            raise DatabaseError(
                "The migration files must be consecutive, starting at 001."
            )
        async with self.transaction() as conn:
            async with conn.execute("PRAGMA application_id") as cursor:
                app_id = (await cursor.fetchone())[0]
            async with conn.execute("PRAGMA user_version") as cursor:
                version = (await cursor.fetchone())[0]
            if version < 0 or version > len(MIGRATIONS):
                raise DatabaseError(
                    f"Unsupported database schema version {version}. Use the matching bot version."
                )
            if app_id != APPLICATION_ID:
                async with conn.execute(
                    "SELECT name FROM sqlite_schema LIMIT 1"
                ) as cursor:
                    has_schema = await cursor.fetchone()
                if app_id != 0 or version != 0 or has_schema:
                    raise DatabaseError(
                        "This file is not a recognized Cosmic ki baddie database. It was left intact."
                    )
                await conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            for current, path in enumerate(MIGRATIONS[version:], start=version + 1):
                for statement in migration_statements(path):
                    await conn.execute(statement)
                await conn.execute(f"PRAGMA user_version = {current}")
        for path in MIGRATIONS[version:]:
            log.info("Applied database migration %s", path.name)

    async def fetchone(self, sql: str, params=()):
        async with self._lock, self.connection.execute(sql, params) as cursor:
            return await cursor.fetchone()

    async def fetchall(self, sql: str, params=()):
        async with self._lock, self.connection.execute(sql, params) as cursor:
            return await cursor.fetchall()

    async def execute(self, sql: str, params=()) -> int:
        async with self._lock, self.connection.execute(sql, params) as cursor:
            return cursor.rowcount
