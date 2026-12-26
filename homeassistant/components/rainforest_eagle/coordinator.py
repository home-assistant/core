"""Rainforest data."""

import asyncio
from datetime import timedelta
import logging
from typing import Any

import aioeagle
from eagle100 import Eagle as Eagle100Reader

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_TYPE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import aiohttp_client
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_CLOUD_ID,
    CONF_HARDWARE_ADDRESS,
    CONF_INSTALL_CODE,
    SUMMATION_DELIVERED,
    SUMMATION_RECEIVED,
    TYPE_EAGLE_100,
)
from .data import UPDATE_100_ERRORS

type RainforestEagleConfigEntry = ConfigEntry[EagleDataCoordinator]

_LOGGER = logging.getLogger(__name__)

# Summations are 48-bit Wh counters, reported here in kWh; some meters
# occasionally send a value at the top of that range instead of the reading.
INVALID_SUMMATION_KWH = (2**48 - 2**32) / 1000


def _discard_invalid_summations(data: dict[str, Any]) -> dict[str, Any]:
    """Replace summation values that cannot be real readings with None."""
    for key in (SUMMATION_DELIVERED, SUMMATION_RECEIVED):
        try:
            value = float(data[key])
        except KeyError, TypeError, ValueError:
            continue
        if value >= INVALID_SUMMATION_KWH:
            _LOGGER.warning("Ignoring invalid %s from meter: %s", key, data[key])
            data[key] = None
    return data


class EagleDataCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Get the latest data from the Eagle device."""

    config_entry: RainforestEagleConfigEntry
    eagle100_reader: Eagle100Reader | None = None
    eagle200_meter: aioeagle.ElectricMeter | None = None

    def __init__(
        self, hass: HomeAssistant, config_entry: RainforestEagleConfigEntry
    ) -> None:
        """Initialize the data object."""
        if config_entry.data[CONF_TYPE] == TYPE_EAGLE_100:
            self.model = "EAGLE-100"
            update_method = self._async_update_data_100
        else:
            self.model = "EAGLE-200"
            update_method = self._async_update_data_200

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=config_entry.data[CONF_CLOUD_ID],
            update_interval=timedelta(seconds=30),
            update_method=update_method,
        )

    @property
    def cloud_id(self):
        """Return the cloud ID."""
        return self.config_entry.data[CONF_CLOUD_ID]

    @property
    def hardware_address(self):
        """Return hardware address of meter."""
        return self.config_entry.data[CONF_HARDWARE_ADDRESS]

    @property
    def is_connected(self):
        """Return if the hub is connected to the electric meter."""
        if self.eagle200_meter:
            return self.eagle200_meter.is_connected

        return True

    async def _async_update_data_200(self) -> dict[str, Any]:
        """Get the latest data from the Eagle-200 device."""
        if (eagle200_meter := self.eagle200_meter) is None:
            hub = aioeagle.EagleHub(
                aiohttp_client.async_get_clientsession(self.hass),
                self.cloud_id,
                self.config_entry.data[CONF_INSTALL_CODE],
                host=self.config_entry.data[CONF_HOST],
                protocol="auto",
                ssl=False,
            )
            eagle200_meter = aioeagle.ElectricMeter.create_instance(
                hub, self.hardware_address
            )
            is_connected = True
        else:
            is_connected = eagle200_meter.is_connected

        async with asyncio.timeout(30):
            data = await eagle200_meter.get_device_query()

        # The first readings decide which sensors to create
        if not data and (self.eagle200_meter is None or eagle200_meter.is_connected):
            raise UpdateFailed("Gateway returned no readings")

        if self.eagle200_meter is None:
            self.eagle200_meter = eagle200_meter
        elif is_connected and not eagle200_meter.is_connected:
            _LOGGER.warning("Lost connection with electricity meter")

        _LOGGER.debug("API data: %s", data)
        return _discard_invalid_summations(
            {var["Name"]: var["Value"] for var in data.values()}
        )

    async def _async_update_data_100(self) -> dict[str, Any]:
        """Get the latest data from the Eagle-100 device."""
        try:
            data = await self.hass.async_add_executor_job(self._fetch_data_100)
        except UPDATE_100_ERRORS as error:
            raise UpdateFailed from error

        _LOGGER.debug("API data: %s", data)
        return _discard_invalid_summations(data)

    def _fetch_data_100(self):
        """Fetch and return the four sensor values in a dict."""
        if self.eagle100_reader is None:
            self.eagle100_reader = Eagle100Reader(
                self.cloud_id,
                self.config_entry.data[CONF_INSTALL_CODE],
                self.config_entry.data[CONF_HOST],
            )

        out = {}

        resp = self.eagle100_reader.get_instantaneous_demand()["InstantaneousDemand"]
        out["zigbee:InstantaneousDemand"] = resp["Demand"]

        resp = self.eagle100_reader.get_current_summation()["CurrentSummation"]
        out["zigbee:CurrentSummationDelivered"] = resp["SummationDelivered"]
        out["zigbee:CurrentSummationReceived"] = resp["SummationReceived"]

        return out
