"""DataUpdateCoordinator for the London Air integration."""

import logging
from typing import override

from pylondonair import (
    LondonAirClient,
    LondonAirConnectionError,
    LondonAirData,
    LondonAirUpdateError,
    Pollutant,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .const import DOMAIN, SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)

type LondonAirConfigEntry = ConfigEntry[LondonAirCoordinator]


class LondonAirCoordinator(DataUpdateCoordinator[LondonAirData]):
    """Define an object to hold London Air data."""

    config_entry: LondonAirConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: LondonAirConfigEntry,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=SCAN_INTERVAL,
        )
        self._client = LondonAirClient(session=async_get_clientsession(hass))
        self._pollutant_index: dict[tuple[str, str, str], Pollutant] = {}

    @override
    async def _async_update_data(self) -> LondonAirData:
        """Fetch the latest data from the API."""
        try:
            data = await self._client.async_update()
        except LondonAirConnectionError as error:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="update_unreachable",
            ) from error
        except LondonAirUpdateError as error:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
            ) from error
        self._pollutant_index = {
            (name, site.site_code, pollutant.code): pollutant
            for name, authority in data.authorities.items()
            for site in authority.sites
            for pollutant in site.pollutants
        }
        return data

    def find_pollutant(self, name: str, site_code: str, code: str) -> Pollutant | None:
        """Return the current pollutant for a site and code, if present."""
        return self._pollutant_index.get((name, site_code, code))
