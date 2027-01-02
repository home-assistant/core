"""Store backup configuration."""

from typing import TYPE_CHECKING, Any, TypedDict, override

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .const import DOMAIN

if TYPE_CHECKING:
    from .config import StoredBackupConfig
    from .manager import BackupManager, StoredKnownBackup

STORE_DELAY_SAVE = 30
STORAGE_KEY = DOMAIN
STORAGE_VERSION = 1
STORAGE_VERSION_MINOR = 10


class StoredBackupData(TypedDict):
    """Represent the stored backup config."""

    backups: list[StoredKnownBackup]
    config: StoredBackupConfig


class _BackupStore(Store[StoredBackupData]):
    """Class to help storing backup data."""

    # Maximum version we support reading for forward compatibility.
    # This allows reading data written by a newer HA version after downgrade.
    _MAX_READABLE_VERSION = 2

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize storage class."""
        super().__init__(
            hass,
            STORAGE_VERSION,
            STORAGE_KEY,
            max_readable_version=self._MAX_READABLE_VERSION,
            minor_version=STORAGE_VERSION_MINOR,
            # The store persists the automatic backup password in plaintext.
            private=True,
            owner=DOMAIN,
        )

    @override
    async def _async_migrate_func(
        self,
        old_major_version: int,
        old_minor_version: int,
        old_data: dict[str, Any],
    ) -> dict[str, Any]:
        """Migrate to the new version."""
        data = old_data
        if old_major_version == 1:
            if old_minor_version < 3:
                # Version 1.2 bumped to 1.3 because 1.2 was changed several
                # times during development.
                # Version 1.3 adds per agent settings, configurable backup time
                # and custom days
                data["config"]["agents"] = {}
                data["config"]["schedule"]["time"] = None
                if (state := data["config"]["schedule"]["state"]) in ("daily", "never"):
                    data["config"]["schedule"]["days"] = []
                    data["config"]["schedule"]["recurrence"] = state
                else:
                    data["config"]["schedule"]["days"] = [state]
                    data["config"]["schedule"]["recurrence"] = "custom_days"
            if old_minor_version < 4:
                # Workaround for a bug in frontend which incorrectly set days to 0
                # instead of to None for unlimited retention.
                if data["config"]["retention"]["copies"] == 0:
                    data["config"]["retention"]["copies"] = None
                if data["config"]["retention"]["days"] == 0:
                    data["config"]["retention"]["days"] = None
            if old_minor_version < 5:
                # Version 1.5 adds automatic_backups_configured
                data["config"]["automatic_backups_configured"] = (
                    data["config"]["create_backup"]["password"] is not None
                )
            if old_minor_version < 6:
                # Version 1.6 adds agent retention settings
                for agent in data["config"]["agents"]:
                    data["config"]["agents"][agent]["retention"] = None
            if old_minor_version < 7:
                # Version 1.7 adds failing addons and folders
                for backup in data["backups"]:
                    backup["failed_addons"] = []
                    backup["failed_folders"] = []
            # Version 1.8 does not change the data. The minor version was bumped
            # so that stores written before the store was made private are
            # rewritten once, with mode 0600, on the first load.
            if old_minor_version < 9:
                # Version 1.9 adds the size of the last completed automatic backup
                data["config"]["last_completed_automatic_backup_size"] = None
            if old_minor_version < 10:
                # Version 1.10 adds the last manual backup
                data["config"]["last_attempted_manual_backup"] = None
                data["config"]["last_completed_manual_backup"] = None
                data["config"]["last_completed_manual_backup_size"] = None

        # Note: We allow reading data with major version 2 in which the unused key
        # data["config"]["schedule"]["state"] will be removed. The bump to 2 is
        # planned to happen after a 6 month quiet period with no minor version
        # changes.
        # Reject if major version is higher than _MAX_READABLE_VERSION.
        if old_major_version > self._MAX_READABLE_VERSION:
            raise NotImplementedError
        return data


class BackupStore:
    """Store backup config."""

    def __init__(self, hass: HomeAssistant, manager: BackupManager) -> None:
        """Initialize the backup store."""
        self._hass = hass
        self._manager = manager
        self._store = _BackupStore(hass)

    async def load(self) -> StoredBackupData | None:
        """Load the store."""
        return await self._store.async_load()

    @callback
    def save(self) -> None:
        """Save config."""
        self._store.async_delay_save(self._data_to_save, STORE_DELAY_SAVE)

    @callback
    def _data_to_save(self) -> StoredBackupData:
        """Return data to save."""
        return {
            "backups": self._manager.known_backups.to_list(),
            "config": self._manager.config.data.to_dict(),
        }
