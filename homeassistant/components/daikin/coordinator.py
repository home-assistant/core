"""Coordinator for Daikin integration."""

from datetime import timedelta
import logging
from typing import override

from aiohttp.web_exceptions import HTTPForbidden
from pydaikin.daikin_base import Appliance
from pydaikin.daikin_brp072c import DaikinBRP072C
from pydaikin.daikin_skyfi import DaikinSkyFi
from pydaikin.exceptions import DaikinException

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, TIMEOUT_SEC

_LOGGER = logging.getLogger(__name__)

type DaikinConfigEntry = ConfigEntry[DaikinCoordinator]


class DaikinCoordinator(DataUpdateCoordinator[None]):
    """Class to manage fetching Daikin data."""

    config_entry: DaikinConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: DaikinConfigEntry, device: Appliance
    ) -> None:
        """Initialize global Daikin data updater."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=device.values.get("name", DOMAIN),
            update_interval=timedelta(seconds=TIMEOUT_SEC),
        )
        self.device = device

    @override
    async def _async_update_data(self) -> None:
        try:
            await self.device.update_status()
        except HTTPForbidden as err:
            # Only the adapter types that use the API key or the password can
            # be given a new one
            conf = self.config_entry.data
            if not (
                (conf.get(CONF_API_KEY) and isinstance(self.device, DaikinBRP072C))
                or (conf.get(CONF_PASSWORD) and isinstance(self.device, DaikinSkyFi))
            ):
                raise
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
                translation_placeholders={"host": conf[CONF_HOST]},
            ) from err
        except DaikinException as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="error_communicating",
                translation_placeholders={"error": str(err)},
            ) from err
