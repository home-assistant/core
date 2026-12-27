"""Coordinator for Vallox ventilation units."""

import logging
from typing import override

from vallox_websocket_api import MetricData, Vallox, ValloxApiException

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, STATE_SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)

type ValloxConfigEntry = ConfigEntry[ValloxDataUpdateCoordinator]


class ValloxDataUpdateCoordinator(DataUpdateCoordinator[MetricData]):
    """The DataUpdateCoordinator for Vallox."""

    config_entry: ValloxConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ValloxConfigEntry,
        client: Vallox,
    ) -> None:
        """Initialize Vallox data coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{config_entry.data[CONF_NAME]} DataUpdateCoordinator",
            update_interval=STATE_SCAN_INTERVAL,
        )
        self.client = client

    @override
    async def _async_update_data(self) -> MetricData:
        """Fetch state update."""
        _LOGGER.debug("Updating Vallox state cache")

        try:
            data = await self.client.fetch_metric_data()
        except ValloxApiException as err:
            raise UpdateFailed("Error during state cache update") from err

        # Legacy entries have no unique ID until they are set up.
        unique_id = self.config_entry.unique_id
        if unique_id and str(data.uuid) != unique_id:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="different_unit",
                translation_placeholders={"host": self.config_entry.data[CONF_HOST]},
            )

        return data
