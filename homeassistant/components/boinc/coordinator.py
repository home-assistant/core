"""Data update coordinator for the BOINC integration."""

from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import override

from aioboinc import BOINCAuthError, BOINCError, CcStatus, HostInfo, Result, RPCClient

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL = timedelta(seconds=60)

type BoincConfigEntry = ConfigEntry[BoincCoordinator]


@dataclass
class BoincData:
    """State of a BOINC client."""

    cc_status: CcStatus
    results: list[Result]


class BoincCoordinator(DataUpdateCoordinator[BoincData]):
    """Poll a BOINC client."""

    config_entry: BoincConfigEntry
    host_info: HostInfo

    def __init__(
        self, hass: HomeAssistant, entry: BoincConfigEntry, client: RPCClient
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=entry.title,
            update_interval=SCAN_INTERVAL,
        )
        self.client = client

    async def _async_connect(self) -> None:
        """Connect and authorize, unless the connection is still up."""
        if not self.client.connected:
            await self.client.connect()
            await self.client.authorize()

    @override
    async def _async_setup(self) -> None:
        try:
            await self._async_connect()
            self.host_info = await self.client.get_host_info()
        except BOINCAuthError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except BOINCError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err

    @override
    async def _async_update_data(self) -> BoincData:
        try:
            await self._async_connect()
            cc_status = await self.client.get_cc_status()
            results = await self.client.get_results()
        except BOINCAuthError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except BOINCError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN, translation_key="cannot_connect"
            ) from err
        return BoincData(cc_status=cc_status, results=results)
