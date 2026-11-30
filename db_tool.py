"""Command-line SQLite backup, verification, and restoration."""

import argparse
import logging
import os
import sqlite3
from pathlib import Path

from config import ROOT, configure_logging, load_environment
from database.maintenance import instance_lock, snapshot, verify
from database.manager import DatabaseError
from hosting import ConfigurationError, Hosting, check_not_temporary


def full_path(value: str) -> Path:
    return Path(value).expanduser().resolve()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("backup", "verify", "restore"):
        sub = commands.add_parser(name)
        sub.add_argument("file", type=full_path)
        if name != "verify":
            sub.add_argument(
                "--database",
                type=full_path,
                help="Override DATABASE_PATH for this operation.",
            )
    args = parser.parse_args()
    load_environment()
    os.umask(0o077)
    try:
        configure_logging()
        if args.command == "verify":
            version = verify(args.file)
            result = args.file
        else:
            hosting = Hosting.from_env(os.environ)
            database = args.database or hosting.database_path(ROOT, os.environ)
            if args.command == "backup":
                check_not_temporary(args.file)
                version = snapshot(database, args.file)
                result = args.file
            else:
                hosting.check_storage(database)
                with instance_lock(database):
                    version = snapshot(args.file, database)
                result = database
        print(f"{args.command.capitalize()} OK (schema {version}) — {result}")
        return 0
    except (ConfigurationError, DatabaseError, OSError, sqlite3.Error) as error:
        logging.getLogger(__name__).error(
            "%s failed: %s", args.command.capitalize(), error
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
