"""Constants for the Backup integration."""

from logging import getLogger
from typing import TYPE_CHECKING

from homeassistant.util.hass_dict import HassKey

if TYPE_CHECKING:
    from .manager import BackupManager

BUF_SIZE = 2**20 * 4  # 4MB
DOMAIN = "backup"
DATA_MANAGER: HassKey[BackupManager] = HassKey(DOMAIN)
LOGGER = getLogger(__package__)

# Names of incomplete archives, a complete one gets the name of its backup.
PARTIAL_ARCHIVE = "ha_backup_*.partial"

EXCLUDE_FROM_BACKUP = [
    "**/__pycache__/*",
    "**/.DS_Store",
    ".HA_RESTORE",
    # SQLite creates this file again when the database is opened.
    "**/*.db-shm",
    "*.log.*",
    "*.log",
    "backups/*.tar",
    f"backups/{PARTIAL_ARCHIVE}",
    "tmp_backups/*.tar",
    f"tmp_backups/{PARTIAL_ARCHIVE}",
    "OZW_Log.txt",
    "tts/*",
    ".cache/*",
]

# The database may be in a subdirectory of the config dir
EXCLUDE_DATABASE_FROM_BACKUP = [
    "**/home-assistant_v2.db",
    "**/home-assistant_v2.db-wal",
]

SECURETAR_CREATE_VERSION = 3
