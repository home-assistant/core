"""Coordinator for the Bosch Alarm firmware catalog."""

from datetime import timedelta
import logging
from typing import override

from bosch_alarm_mode2.firmware import FirmwareCatalog, FirmwareCatalogError

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

FIRMWARE_SCAN_INTERVAL = timedelta(hours=24)
FIRMWARE_RETRY_INTERVAL = timedelta(hours=1)

FIRMWARE_COORDINATOR_KEY: HassKey[BoschAlarmFirmwareCoordinator] = HassKey(DOMAIN)


class BoschAlarmFirmwareCoordinator(DataUpdateCoordinator[FirmwareCatalog]):
    """Fetch the firmware catalog once for all panels."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the firmware coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=None,
            name=f"{DOMAIN}_firmware",
            update_interval=FIRMWARE_SCAN_INTERVAL,
        )

    @override
    async def _async_update_data(self) -> FirmwareCatalog:
        """Fetch the firmware catalog."""
        try:
            catalog = await FirmwareCatalog.fetch(async_get_clientsession(self.hass))
        except FirmwareCatalogError as err:
            # The network may not be up yet, for example right after boot.
            self.update_interval = FIRMWARE_RETRY_INTERVAL
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="firmware_check_failed",
            ) from err
        self.update_interval = FIRMWARE_SCAN_INTERVAL
        return catalog
