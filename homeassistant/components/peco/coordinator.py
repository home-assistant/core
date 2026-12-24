"""DataUpdateCoordinator for the PECO Outage Counter integration."""

from dataclasses import dataclass
from datetime import timedelta
from typing import override

from aiohttp import ClientError
from peco import (
    AlertResults,
    BadJSONError,
    HttpError,
    OutageResults,
    PecoOutageApi,
    UnresponsiveMeterError,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import CONF_COUNTY, LOGGER, OUTAGE_SCAN_INTERVAL, SMART_METER_SCAN_INTERVAL


@dataclass
class PECOCoordinatorData:
    """Data class to hold PECO outage and alert results."""

    outages: OutageResults
    alerts: AlertResults | None


@dataclass
class PecoRuntimeData:
    """Runtime data for the PECO integration."""

    outage_coordinator: PecoOutageCoordinator
    meter_coordinator: PecoSmartMeterCoordinator | None = None


type PecoConfigEntry = ConfigEntry[PecoRuntimeData]


class PecoOutageCoordinator(DataUpdateCoordinator[PECOCoordinatorData]):
    """Coordinator for PECO outage data."""

    config_entry: PecoConfigEntry

    def __init__(self, hass: HomeAssistant, entry: PecoConfigEntry) -> None:
        """Initialize the outage coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name="PECO Outage Count",
            update_interval=timedelta(minutes=OUTAGE_SCAN_INTERVAL),
        )
        self._api = PecoOutageApi()
        self._websession = async_get_clientsession(hass)
        self._county: str = entry.data[CONF_COUNTY]
        self._alerts_unavailable_logged = False

    @override
    async def _async_update_data(self) -> PECOCoordinatorData:
        """Fetch data from API."""
        try:
            outages = (
                await self._api.get_outage_totals(self._websession)
                if self._county == "TOTAL"
                else await self._api.get_outage_count(self._county, self._websession)
            )
        except HttpError as err:
            raise UpdateFailed(f"Error fetching data: {err}") from err
        except BadJSONError as err:
            raise UpdateFailed(f"Error parsing data: {err}") from err

        # The map alert is fetched separately, so that a failure to read it
        # does not discard the outage counts fetched above.
        alerts: AlertResults | None = None
        try:
            alerts = await self._api.get_map_alerts(self._websession)
        except (HttpError, BadJSONError, TimeoutError, ClientError) as err:
            if not self._alerts_unavailable_logged:
                LOGGER.info("The PECO map alert is unavailable: %s", err)
                self._alerts_unavailable_logged = True
        else:
            if self._alerts_unavailable_logged:
                LOGGER.info("The PECO map alert is available again")
                self._alerts_unavailable_logged = False
        return PECOCoordinatorData(outages, alerts)


class PecoSmartMeterCoordinator(DataUpdateCoordinator[bool]):
    """Coordinator for PECO smart meter data."""

    config_entry: PecoConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: PecoConfigEntry, phone_number: str
    ) -> None:
        """Initialize the smart meter coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name="PECO Smart Meter",
            update_interval=timedelta(minutes=SMART_METER_SCAN_INTERVAL),
        )
        self._api = PecoOutageApi()
        self._websession = async_get_clientsession(hass)
        self._phone_number = phone_number

    @override
    async def _async_update_data(self) -> bool:
        """Fetch data from API."""
        try:
            data = await self._api.meter_check(self._phone_number, self._websession)
        except UnresponsiveMeterError as err:
            raise UpdateFailed("Unresponsive meter") from err
        except HttpError as err:
            raise UpdateFailed(f"Error fetching data: {err}") from err
        except BadJSONError as err:
            raise UpdateFailed(f"Error parsing data: {err}") from err
        return data
