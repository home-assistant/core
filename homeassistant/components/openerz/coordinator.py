"""Data update coordinator for the Open ERZ integration."""

from datetime import timedelta
import logging
from typing import override

from openerz_api_async import OpenERZClient, OpenERZError, Pickup

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import CONF_WASTE_TYPE, CONF_ZIP, DOMAIN

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(hours=12)

# How many days ahead to look for the next pickup. Some types, such as special
# waste, are collected only once or twice a year.
PICKUP_DAY_OFFSET = 365

type OpenERZConfigEntry = ConfigEntry[OpenERZCoordinator]


async def async_get_next_pickup(
    client: OpenERZClient, zip_code: int, waste_type: str
) -> Pickup | None:
    """Return the next pickup, counting days in the Home Assistant time zone."""
    return await client.get_next_pickup(
        waste_type,
        zip_code=zip_code,
        days=PICKUP_DAY_OFFSET,
        today=dt_util.now().date(),
    )


class OpenERZCoordinator(DataUpdateCoordinator[Pickup | None]):
    """Coordinator fetching the next pickup."""

    config_entry: OpenERZConfigEntry

    def __init__(self, hass: HomeAssistant, config_entry: OpenERZConfigEntry) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        self.client = OpenERZClient(async_get_clientsession(hass))

    @override
    async def _async_update_data(self) -> Pickup | None:
        """Fetch the next pickup."""
        try:
            return await async_get_next_pickup(
                self.client,
                self.config_entry.data[CONF_ZIP],
                self.config_entry.data[CONF_WASTE_TYPE],
            )
        except OpenERZError as err:
            raise UpdateFailed(f"Error communicating with OpenERZ: {err}") from err
