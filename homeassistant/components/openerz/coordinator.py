"""Data update coordinator for the Open ERZ integration."""

import asyncio
from datetime import timedelta
import logging
from typing import override

from openerz_api.main import OpenERZConnector

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_WASTE_TYPE, CONF_ZIP, DOMAIN

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(hours=12)

# How many days ahead to look for the next pickup. Some types, such as special
# waste, are collected only once or twice a year.
PICKUP_DAY_OFFSET = 365

# openerz-api does not set a request timeout
FETCH_TIMEOUT = 30

type OpenERZConfigEntry = ConfigEntry[OpenERZCoordinator]


class CannotConnect(HomeAssistantError):
    """Error to indicate the OpenERZ API cannot be reached."""


def _fetch_next_pickup(zip_code: int, waste_type: str) -> str | None:
    """Fetch the date of the next pickup.

    openerz-api does not raise on errors: it logs a failed request and then
    raises AttributeError on the missing response, and it returns None for an
    error response, the same as when there is no pickup. A new connector is
    used for every request because it keeps the last response, so a failed
    request on a reused connector would return the previous result.
    """
    connector = OpenERZConnector(zip_code, waste_type)
    try:
        next_pickup = connector.find_next_pickup(day_offset=PICKUP_DAY_OFFSET)
    except (AttributeError, ValueError) as err:
        # ValueError: the response is not valid JSON
        raise CannotConnect from err
    if not connector.last_api_response.ok:
        raise CannotConnect
    return next_pickup


async def async_fetch_next_pickup(
    hass: HomeAssistant, zip_code: int, waste_type: str
) -> str | None:
    """Fetch the date of the next pickup, raising CannotConnect on failure."""
    try:
        async with asyncio.timeout(FETCH_TIMEOUT):
            return await hass.async_add_executor_job(
                _fetch_next_pickup, zip_code, waste_type
            )
    except TimeoutError as err:
        raise CannotConnect from err


class OpenERZCoordinator(DataUpdateCoordinator[str | None]):
    """Coordinator fetching the date of the next pickup."""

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

    @override
    async def _async_update_data(self) -> str | None:
        """Fetch the date of the next pickup."""
        try:
            return await async_fetch_next_pickup(
                self.hass,
                self.config_entry.data[CONF_ZIP],
                self.config_entry.data[CONF_WASTE_TYPE],
            )
        except CannotConnect as err:
            raise UpdateFailed("Cannot connect to the OpenERZ API") from err
