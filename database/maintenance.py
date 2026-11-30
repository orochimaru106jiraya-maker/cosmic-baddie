"""Verified SQLite snapshots, fresh-path restores, and a process lock."""

import os
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

from database.manager import (
    APPLICATION_ID,
    MIGRATIONS,
    SIDECARS,
    DatabaseError,
    check_db_path,
    install_database,
)


@contextmanager
def instance_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the file itself in place so waiting processes always lock the same inode.
    with path.with_name(f"{path.name}.run-lock").open("ab+") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                if not handle.read(1):
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise DatabaseError(
                f"Could not lock {path}. Stop the bot or maintenance process using it."
            ) from error
        yield


def inspect_connection(conn: sqlite3.Connection) -> int:
    app_id = conn.execute("PRAGMA application_id").fetchone()[0]
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if app_id != APPLICATION_ID or not 1 <= version <= len(MIGRATIONS):
        raise DatabaseError(
            "Unsupported or unrecognized Cosmic ki baddie database format."
        )
    if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise DatabaseError("SQLite integrity check failed.")
    if conn.execute("PRAGMA foreign_key_check").fetchone():
        raise DatabaseError("SQLite foreign key check failed.")
    return version


def verify(path: Path) -> int:
    check_db_path(path, require_existing=True)
    with closing(
        sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=10)
    ) as conn:
        return inspect_connection(conn)


def check_destination(path: Path) -> None:
    for candidate in (path, *(Path(f"{path}{suffix}") for suffix in SIDECARS)):
        if candidate.exists() or candidate.is_symlink():
            raise DatabaseError(
                f"Refusing to overwrite {candidate}. Choose an unused path."
            )


def snapshot(source: Path, destination: Path) -> int:
    check_db_path(source, require_existing=True)
    check_destination(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, staging_name = tempfile.mkstemp(
        dir=destination.parent, prefix=".cosmic-backup-"
    )
    os.close(descriptor)
    staging = Path(staging_name)
    try:
        with (
            closing(
                sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True, timeout=10)
            ) as original,
            closing(sqlite3.connect(staging, timeout=10)) as copy,
        ):
            original.backup(copy, pages=128)
            copy.execute("PRAGMA journal_mode = DELETE").fetchone()
            version = inspect_connection(copy)
        check_destination(destination)
        install_database(staging, destination)
        return version
    finally:
        staging.unlink(missing_ok=True)
