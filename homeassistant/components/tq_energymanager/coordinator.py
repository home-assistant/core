"""Data update coordinator for the tq_energymanager integration."""

from datetime import timedelta
import logging
from typing import override

from tqenergymanager300 import (
    TqEnergyManagerAuthenticationError,
    TqEnergyManagerConnectionError,
    TqEnergyManagerError,
    TqEnergyManagerJsonClient,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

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

    @override
    async def _async_update_data(self) -> dict[str, float]:
        """Fetch data from the device; the library handles (re-)login."""
        try:
            return await self.hass.async_add_executor_job(self.client.fetch_data)
        except TqEnergyManagerAuthenticationError as err:
            raise ConfigEntryAuthFailed("Invalid credentials") from err
        except TqEnergyManagerConnectionError as err:
            raise UpdateFailedUnreachable(f"Device is unreachable: {err}") from err
        except TqEnergyManagerError as err:
            raise UpdateFailed(f"Error fetching data: {err}") from err
