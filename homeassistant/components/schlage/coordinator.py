"""DataUpdateCoordinator for the Schlage integration."""

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import override

from pyschlage.aio import Lock, Schlage
from pyschlage.log import LockLog

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import API_ERRORS, AUTH_ERRORS, DOMAIN, LOGGER, UPDATE_INTERVAL


@dataclass
class LockData:
    """Container for cached lock data from the Schlage API."""

    lock: Lock
    logs: list[LockLog]


type SchlageConfigEntry = ConfigEntry[SchlageDataUpdateCoordinator]


class SchlageDataUpdateCoordinator(DataUpdateCoordinator[dict[str, LockData]]):
    """The Schlage data update coordinator."""

    config_entry: SchlageConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SchlageConfigEntry,
        username: str,
        api: Schlage,
    ) -> None:
        """Initialize the class."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN} ({username})",
            update_interval=UPDATE_INTERVAL,
        )
        self.data = {}
        self.api = api
        self.new_locks_callbacks: list[Callable[[dict[str, LockData]], None]] = []
        self._device_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._lock_versions: defaultdict[str, int] = defaultdict(int)
        self.async_add_listener(self._add_remove_locks)

    async def async_send_command(
        self, device_id: str, command: Callable[[Lock], Awaitable[Lock]]
    ) -> None:
        """Serialize a command per device and publish the returned snapshot."""
        async with self._device_locks[device_id]:
            if (lock_data := self.data.get(device_id)) is None:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="schlage_command_failed",
                )
            try:
                lock = await command(lock_data.lock)
            except (*AUTH_ERRORS, *API_ERRORS) as ex:
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="schlage_command_failed",
                ) from ex
            if (lock_data := self.data.get(device_id)) is None:
                return
            self._lock_versions[device_id] += 1
            self.data = {
                **self.data,
                device_id: LockData(lock=lock, logs=lock_data.logs),
            }
            self.async_update_listeners()

    @override
    async def _async_update_data(self) -> dict[str, LockData]:
        """Fetch the latest data from the Schlage API."""
        versions = dict(self._lock_versions)
        try:
            locks = await self.api.get_locks()
        except AUTH_ERRORS as ex:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="schlage_auth_failed"
            ) from ex
        except API_ERRORS as ex:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="schlage_refresh_failed"
            ) from ex
        try:
            async with asyncio.TaskGroup() as tg:
                tasks = [
                    tg.create_task(self._async_get_lock_data(lock)) for lock in locks
                ]
        except* ConfigEntryAuthFailed as eg:
            raise eg.exceptions[0] from eg.exceptions[0].__cause__
        result: dict[str, LockData] = {}
        for task in tasks:
            lock_data = task.result()
            device_id = lock_data.lock.device_id
            if (
                self._lock_versions.get(device_id) != versions.get(device_id)
                and (current := self.data.get(device_id)) is not None
            ):
                lock_data = LockData(lock=current.lock, logs=lock_data.logs)
            result[device_id] = lock_data
        return result

    async def _async_get_lock_data(self, lock: Lock) -> LockData:
        logs: list[LockLog] = []
        previous_lock_data = None
        if self.data and (previous_lock_data := self.data.get(lock.device_id)):
            # Default to the previous data, in case a refresh fails.
            # It's not critical if we don't have the freshest data.
            logs = previous_lock_data.logs
        try:
            logs = await self.api.get_logs(lock)
        except AUTH_ERRORS as ex:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="schlage_auth_failed"
            ) from ex
        except API_ERRORS as ex:
            LOGGER.debug('Failed to read logs for lock "%s": %s', lock.name, ex)

        return LockData(lock=lock, logs=logs)

    @callback
    def _add_remove_locks(self) -> None:
        """Add newly discovered locks and remove nonexistent locks."""
        device_registry = dr.async_get(self.hass)
        devices = dr.async_entries_for_config_entry(
            device_registry, self.config_entry.entry_id
        )
        previous_locks = set()
        previous_locks_by_lock_id = {}
        for device in devices:
            for domain, identifier in device.identifiers:
                if domain == DOMAIN:
                    previous_locks.add(identifier)
                    previous_locks_by_lock_id[identifier] = device
                    continue
        current_locks = set(self.data.keys())

        if removed_locks := previous_locks - current_locks:
            LOGGER.debug("Removed locks: %s", ", ".join(removed_locks))
            for lock_id in removed_locks:
                self._device_locks.pop(lock_id, None)
                self._lock_versions.pop(lock_id, None)
                device_registry.async_remove_device(
                    previous_locks_by_lock_id[lock_id].id
                )

        if new_lock_ids := current_locks - previous_locks:
            LOGGER.debug("New locks found: %s", ", ".join(new_lock_ids))
            new_locks = {lock_id: self.data[lock_id] for lock_id in new_lock_ids}
            for new_lock_callback in self.new_locks_callbacks:
                new_lock_callback(new_locks)
