"""Data update coordinator for Pironman 5."""

from datetime import timedelta
import logging
from typing import Any, override

from pironman import PironmanClient, PironmanError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN
from .helpers import has_measurements

_LOGGER = logging.getLogger(__name__)

type PironmanConfigEntry = ConfigEntry[PironmanCoordinator]


class PironmanCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinate Pironman sensor updates."""

    config_entry: PironmanConfigEntry

    def __init__(self, hass: HomeAssistant, entry: PironmanConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=30),
        )

        self.client = PironmanClient(
            entry.data[CONF_HOST],
            async_get_clientsession(hass),
            port=entry.data[CONF_PORT],
        )

    @override
    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch sensor data from the configured device."""
        try:
            identity = await self.client.async_get_device_identity()
        except PironmanError as err:
            raise UpdateFailed("Unable to communicate with Pironman") from err

        if identity is None or identity != self.config_entry.unique_id:
            raise UpdateFailed("Device identity mismatch")

        try:
            data = await self.client.async_get_data()
        except PironmanError as err:
            raise UpdateFailed("Unable to communicate with Pironman") from err

        if not has_measurements(data):
            raise UpdateFailed("No supported measurements")

        return data
