"""Resolve hosting defaults and check the storage visible to this process."""

import logging
import os
import re
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)
PLATFORMS = {"auto", "railway", "bot-hosting"}


class ConfigurationError(ValueError):
    pass


def env_bool(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    value = env.get(name, "").strip().lower()
    if not value:
        return default
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ConfigurationError(f"{name} must be true or false.")


@dataclass(frozen=True)
class Hosting:
    platform: str
    railway_runtime: bool
    railway_mount: Path | None
    persistent_confirmed: bool

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Hosting":
        selection = env.get("HOSTING_PLATFORM", "auto").strip().lower() or "auto"
        if selection not in PLATFORMS:
            raise ConfigurationError(
                "HOSTING_PLATFORM must be auto, railway, or bot-hosting."
            )
        mount = env.get("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
        railway = bool(
            mount or env.get("RAILWAY_DEPLOYMENT_ID") or env.get("RAILWAY_PROJECT_ID")
        )
        platform = selection
        if selection == "auto":
            if railway:
                platform = "railway"
            elif env.get("P_SERVER_UUID") or env.get("STARTUP_FILE"):
                platform = "bot-hosting"
            else:
                platform = "local"
        return cls(
            platform,
            railway,
            Path(mount).resolve() if mount else None,
            env_bool(env, "DATABASE_PERSISTENT"),
        )

    def database_path(self, root: Path, env: Mapping[str, str]) -> Path:
        default = "/data/cosmic.db" if self.platform == "railway" else "data/cosmic.db"
        path = Path(env.get("DATABASE_PATH", "").strip() or default).expanduser()
        return (root / path).resolve()

    def check_storage(self, path: Path) -> None:
        """Never create a database on a known temporary filesystem."""
        check_not_temporary(path)
        if self.railway_runtime:
            mount = self.railway_mount
            mounted = mount and (
                mount.is_mount() or any(point == mount for point, _ in mounts())
            )
            if not mounted or path == mount or not path.is_relative_to(mount):
                log.warning(
                    "Database is outside a verified Railway volume and may be lost: %s",
                    path,
                )
                raise ConfigurationError(
                    "Attach a Railway volume and put DATABASE_PATH under its mount path."
                )
            log.info("Verified Railway volume mounted at %s", mount)
        elif self.persistent_confirmed:
            log.info("Administrator confirmed persistent storage for %s", path)
        else:
            log.warning(
                "Storage retention for %s is unverified. Confirm with your host and verify "
                "the same database survives a restart before setting DATABASE_PERSISTENT=true.",
                path,
            )


def mounts():
    """Yield Linux mount points and filesystem types where available."""
    try:
        lines = Path("/proc/self/mountinfo").read_text().splitlines()
    except OSError:
        return
    for line in lines:
        left, _, right = line.partition(" - ")
        fields = left.split()
        if len(fields) < 5 or not right:
            continue
        mount = Path(
            re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), fields[4])
        )
        yield mount, right.split()[0]


def check_not_temporary(path: Path) -> None:
    temporary_dirs = {Path(tempfile.gettempdir()).resolve()}
    if os.name == "posix":
        temporary_dirs.update(
            Path(root).resolve() for root in ("/tmp", "/var/tmp", "/run", "/dev/shm")
        )
    candidates = (
        (mount, filesystem)
        for mount, filesystem in mounts()
        if path.is_relative_to(mount)
    )
    _, filesystem = max(
        candidates, key=lambda item: len(item[0].parts), default=(None, None)
    )
    if any(path.is_relative_to(root) for root in temporary_dirs) or filesystem in {
        "tmpfs",
        "ramfs",
    }:
        log.warning("Database path points to temporary storage: %s", path)
        raise ConfigurationError(
            "Choose a persistent directory for this database file."
        )
