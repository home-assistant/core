"""Coordinator for the Lektrico Charging Station integration."""

from datetime import timedelta
from typing import Any, override

import httpx2
from lektricowifi import Device, DeviceConnectionError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_TYPE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_HW_VERSION, CONF_SERIAL_NUMBER, LOGGER

SCAN_INTERVAL = timedelta(seconds=10)

type LektricoConfigEntry = ConfigEntry[LektricoDeviceDataUpdateCoordinator]


class LektricoDeviceDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Data update coordinator for Lektrico device."""

    config_entry: LektricoConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: LektricoConfigEntry) -> None:
        """Initialize a Lektrico Device."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=config_entry,
            name=f"{config_entry.data[CONF_TYPE]}_{config_entry.data[CONF_SERIAL_NUMBER]}",
            update_interval=SCAN_INTERVAL,
        )
        self.device = Device(
            self.config_entry.data[CONF_HOST],
            asyncClient=get_async_client(hass),
        )
        self.serial_number: str = self.config_entry.data[CONF_SERIAL_NUMBER]
        self.board_revision: str = self.config_entry.data[CONF_HW_VERSION]
        self.device_type: str = self.config_entry.data[CONF_TYPE]

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Async Update device state."""
        try:
            return await self.device.device_info(self.device_type)
        except (DeviceConnectionError, httpx2.HTTPError) as lek_ex:
            raise UpdateFailed(lek_ex) from lek_ex
