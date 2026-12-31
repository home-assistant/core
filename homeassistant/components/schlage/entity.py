"""Base entity class for Schlage."""

from collections.abc import Awaitable
from typing import override

from pyschlage.aio import Lock

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import API_ERRORS, AUTH_ERRORS, DOMAIN, MANUFACTURER
from .coordinator import LockData, SchlageDataUpdateCoordinator


class SchlageEntity(CoordinatorEntity[SchlageDataUpdateCoordinator]):
    """Base Schlage entity."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: SchlageDataUpdateCoordinator, device_id: str
    ) -> None:
        """Initialize a Schlage entity."""
        super().__init__(coordinator=coordinator)
        self.device_id = device_id
        self._attr_unique_id = device_id
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            name=self._lock.name,
            manufacturer=MANUFACTURER,
            model=self._lock.model_name,
            serial_number=self._lock.serial_number,
            sw_version=self._lock.firmware_version,
        )

    @property
    def _lock_data(self) -> LockData:
        """Fetch the LockData from our coordinator."""
        return self.coordinator.data[self.device_id]

    @property
    def _lock(self) -> Lock:
        """Fetch the Schlage lock from our coordinator."""
        return self._lock_data.lock

    @property
    @override
    def available(self) -> bool:
        """Return if entity is available."""
        return (
            super().available
            and self.device_id in self.coordinator.data
            and self._lock.connected
        )

    async def _async_send_command(self, coro: Awaitable[Lock]) -> None:
        """Send a command to the lock, updating coordinator data with the returned snapshot."""
        try:
            lock = await coro
        except (*AUTH_ERRORS, *API_ERRORS) as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="schlage_command_failed"
            ) from ex
        if (lock_data := self.coordinator.data.get(self.device_id)) is None:
            return
        self.coordinator.data = {
            **self.coordinator.data,
            self.device_id: LockData(lock=lock, logs=lock_data.logs),
        }
        self.coordinator.async_update_listeners()
