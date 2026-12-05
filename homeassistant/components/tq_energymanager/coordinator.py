"""Data update coordinator for the tq_energymanager integration."""

from datetime import timedelta
import logging
from typing import override

import requests
from tqenergymanager300.tqenergymanager300 import TqEnergyManagerJsonClient

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_SERIALNUMBER, DOMAIN

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=60)

type TqEnergyManagerConfigEntry = ConfigEntry[TqEnergyManagerCoordinator]


class TqEnergyManagerCoordinator(DataUpdateCoordinator[dict[str, float]]):
    """Fetch data from the TQ Energy Manager."""

    config_entry: TqEnergyManagerConfigEntry

    def __init__(
        self, hass: HomeAssistant, config_entry: TqEnergyManagerConfigEntry
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        self.client = TqEnergyManagerJsonClient(
            config_entry.data[CONF_HOST],
            config_entry.data[CONF_SERIALNUMBER],
            config_entry.data[CONF_PASSWORD],
        )

    async def _async_login(self) -> bool:
        """Log in to the device and return whether the credentials were accepted."""
        try:
            return await self.hass.async_add_executor_job(self.client.login)
        except requests.exceptions.RequestException as err:
            raise UpdateFailed(f"Cannot connect to the device: {err}") from err

    @override
    async def _async_setup(self) -> None:
        """Log in once before the first refresh."""
        if not await self._async_login():
            raise ConfigEntryError("Invalid credentials")

    @override
    async def _async_update_data(self) -> dict[str, float]:
        """Fetch data from the device, logging in again if the session expired."""
        try:
            return await self.hass.async_add_executor_job(self.client.fetch_data)
        except requests.exceptions.RequestException, ValueError, KeyError:
            # The session might have expired, so log in again and retry once.
            if not await self._async_login():
                raise UpdateFailed("Invalid credentials") from None
        try:
            return await self.hass.async_add_executor_job(self.client.fetch_data)
        except (requests.exceptions.RequestException, ValueError, KeyError) as err:
            raise UpdateFailed(f"Error fetching data: {err}") from err
