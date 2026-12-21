"""Data update coordinator for VARTA."""

import logging
from typing import override

from pyvartapulseneo import ModbusClient, ModbusData, VartaError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, UPDATE_INTERVAL

_LOGGER = logging.getLogger(__name__)

type VartaConfigEntry = ConfigEntry[VartaCoordinator]


class VartaCoordinator(DataUpdateCoordinator[ModbusData]):
    """Polls the battery over Modbus TCP."""

    config_entry: VartaConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: VartaConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = ModbusClient(config_entry.data[CONF_HOST])

    @override
    async def _async_update_data(self) -> ModbusData:
        try:
            return await self.client.read()
        except VartaError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err
