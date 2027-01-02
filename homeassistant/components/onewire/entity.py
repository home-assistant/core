"""Support for 1-Wire entities."""

import asyncio
import logging
from typing import Any, override

from aio_ownet.exceptions import OWServerError
from aio_ownet.proxy import OWServerStatelessProxy

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class OneWireEntity(Entity):
    """Implementation of a 1-Wire entity."""

    _attr_has_entity_name = True

    def __init__(
        self,
        description: EntityDescription,
        device_id: str,
        device_info: DeviceInfo,
        device_file: str,
        owproxy: OWServerStatelessProxy,
    ) -> None:
        """Initialize the entity."""
        self.entity_description = description
        self._device_id = device_id
        self._attr_unique_id = f"/{device_id}/{description.key}"
        self._attr_device_info = device_info
        self._device_file = device_file
        self._state: str | None = None
        self._owproxy = owproxy
        self._read_lock = asyncio.Lock()

    @property
    def device_id(self) -> str:
        """Return the 1-Wire device ID."""
        return self._device_id

    @property
    @override
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the state attributes of the entity."""
        return {
            "device_file": self._device_file,
        }

    async def _write_value(self, value: bytes) -> None:
        """Write a value to the server."""
        try:
            await self._owproxy.write(self._device_file, value)
        except OWServerError as exc:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"device_file": self._device_file},
            ) from exc

    def _set_unavailable(
        self, err: OWServerError | None = None, *, log_level: int = logging.ERROR
    ) -> None:
        """Mark the entity unavailable and log once on the transition."""
        if self._attr_available:
            _LOGGER.log(log_level, "Error fetching %s data: %s", self.name, err)
            self._attr_available = False
        self._state = None

    async def _async_read_device_file(self, device_file: str) -> bool:
        """Read a value from owserver and update entity availability/state."""
        try:
            state = await self._owproxy.read(device_file)
        except OWServerError as exc:
            self._set_unavailable(exc)
            return False

        if not self._attr_available:
            self._attr_available = True
            _LOGGER.info("Fetching %s data recovered", self.name)
        self._state = state.decode("ascii").strip()
        return True

    async def async_update(self) -> None:
        """Get the latest data from the device."""
        async with self._read_lock:
            await self._async_read_device_file(self._device_file)
