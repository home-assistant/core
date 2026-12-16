"""DataUpdateCoordinator for the Schlage integration."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any, override

from bleak import BleakClient
from bleak_retry_connector import BleakError, establish_connection
from pyschlage import Lock, Schlage
from pyschlage.exceptions import Error as SchlageError, NotAuthorizedError
from pyschlage.log import LockLog
from schlage_ble.lock import KeypadUser, Lock as SenseClient, State
from schlage_ble.recovery import owner
from schlage_ble.session import Session
from schlage_ble.transport import Link, ProtocolError

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, LOGGER, UPDATE_INTERVAL


@dataclass
class LockData:
    """Container for cached lock data from the Schlage API."""

    lock: Lock
    logs: list[LockLog]


type SchlageConfigEntry = ConfigEntry[SchlageDataUpdateCoordinator]


class SchlageDataUpdateCoordinator(DataUpdateCoordinator[dict[str, LockData]]):
    """The Schlage data update coordinator."""

    config_entry: SchlageCombinedConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: SchlageCombinedConfigEntry,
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
        self.async_add_listener(self._add_remove_locks)

    @override
    async def _async_update_data(self) -> dict[str, LockData]:
        """Fetch the latest data from the Schlage API."""
        try:
            locks = await self.hass.async_add_executor_job(self.api.locks)
        except NotAuthorizedError as ex:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="schlage_auth_failed"
            ) from ex
        except SchlageError as ex:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="schlage_refresh_failed"
            ) from ex
        lock_data = await asyncio.gather(
            *(
                self.hass.async_add_executor_job(self._get_lock_data, lock)
                for lock in locks
            )
        )
        return {ld.lock.device_id: ld for ld in lock_data}

    def _get_lock_data(self, lock: Lock) -> LockData:
        logs: list[LockLog] = []
        previous_lock_data = None
        if self.data and (previous_lock_data := self.data.get(lock.device_id)):
            # Default to the previous data, in case a refresh fails.
            # It's not critical if we don't have the freshest data.
            logs = previous_lock_data.logs
        try:
            logs = lock.logs()
        except NotAuthorizedError as ex:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="schlage_auth_failed"
            ) from ex
        except SchlageError as ex:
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
                device_registry.async_remove_device(
                    previous_locks_by_lock_id[lock_id].id
                )

        if new_lock_ids := current_locks - previous_locks:
            LOGGER.debug("New locks found: %s", ", ".join(new_lock_ids))
            new_locks = {lock_id: self.data[lock_id] for lock_id in new_lock_ids}
            for new_lock_callback in self.new_locks_callbacks:
                new_lock_callback(new_locks)


_LOGGER = logging.getLogger(__name__)
CONNECTION_ERRORS = (BleakError, OSError, ProtocolError, ValueError, KeyError)


@asynccontextmanager
async def connect(hass: HomeAssistant, address: str) -> AsyncIterator[Link]:
    """Resolve the adapter for each session so a proxy can be replaced."""
    device = bluetooth.async_ble_device_from_address(hass, address, connectable=True)
    if device is None:
        raise ConnectionError
    client = await establish_connection(BleakClient, device, address)
    try:
        yield Link(client)
    finally:
        await client.disconnect()


def owner_store(hass: HomeAssistant, address: str) -> Store[dict[str, Any]]:
    """Keep the pairing across an interrupted flow or removal and re-add."""
    key = f"{DOMAIN}.{address.replace(':', '').lower()}.owner"
    return Store(hass, 1, key, private=True, atomic_writes=True)


type SchlageCombinedConfigEntry = ConfigEntry[
    SchlageDataUpdateCoordinator | SenseCoordinator
]


class SenseCoordinator(DataUpdateCoordinator[State]):
    """Serialize commands and polls for a single Bluetooth peripheral."""

    config_entry: SchlageCombinedConfigEntry

    def __init__(self, hass: HomeAssistant, entry: SchlageCombinedConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(minutes=2),
        )
        self.address: str = entry.data[CONF_ADDRESS]
        self._gate = asyncio.Lock()
        self._store = owner_store(hass, self.address)

    @asynccontextmanager
    async def _lock(self) -> AsyncIterator[SenseClient]:
        async with self._gate:
            record = await self._store.async_load()
            if not record or record.get("stage") != "ready":
                raise ConnectionError
            async with connect(self.hass, self.address) as link:
                session = Session(link)
                await session.authenticate(owner(record))
                yield SenseClient(session)

    @override
    async def _async_update_data(self) -> State:
        try:
            async with self._lock() as lock:
                return await lock.state()
        except CONNECTION_ERRORS as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="read_failed"
            ) from err

    async def async_set_locked(self, locked: bool) -> None:
        """Publish only a position confirmed by the lock."""
        try:
            async with self._lock() as lock:
                state = await lock.set_locked(locked)
        except CONNECTION_ERRORS as err:
            self.async_set_update_error(err)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="command_failed"
            ) from None
        self.async_set_updated_data(state)

    async def async_keypad_users(self) -> list[KeypadUser]:
        """List named entries without exposing PINs."""
        async with self._lock() as lock:
            users: list[KeypadUser] = await lock.keypad_users()
            return users

    async def async_add_user(self, name: str, pin: str) -> None:
        """Add an unrestricted user and verify the change."""
        async with self._lock() as lock:
            await lock.change("add", name, pin)

    async def async_remove_user(self, user: KeypadUser) -> None:
        """Revoke the selected entry and verify the change."""
        async with self._lock() as lock:
            await lock.revoke_user(user)
