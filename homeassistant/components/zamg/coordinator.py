"""Data Update coordinator for ZAMG weather data."""

from dataclasses import dataclass
from typing import override

from zamg import NwpClient, NwpForecast, ZamgData as ZamgDevice
from zamg.exceptions import ZamgError, ZamgNoDataError

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    TimestampDataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    CONF_STATION_ID,
    DOMAIN,
    FORECAST_UPDATE_INTERVAL,
    LOGGER,
    MIN_TIME_BETWEEN_UPDATES,
)


@dataclass
class ZamgRuntimeData:
    """Runtime data of a ZAMG config entry."""

    coordinator: ZamgDataUpdateCoordinator
    forecast_coordinator: ZamgForecastUpdateCoordinator


type ZamgConfigEntry = ConfigEntry[ZamgRuntimeData]


class ZamgDataUpdateCoordinator(DataUpdateCoordinator[ZamgDevice]):
    """Class to manage fetching ZAMG weather data."""

    config_entry: ZamgConfigEntry
    data: dict = {}
    api_fields: list[str] | None = None

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        entry: ZamgConfigEntry,
    ) -> None:
        """Initialize global ZAMG data updater."""
        self.zamg = ZamgDevice(session=async_get_clientsession(hass))
        self.zamg.set_default_station(entry.data[CONF_STATION_ID])
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=MIN_TIME_BETWEEN_UPDATES,
        )

    @override
    async def _async_update_data(self) -> ZamgDevice:
        """Fetch data from ZAMG api."""
        try:
            if self.api_fields:
                self.zamg.set_parameters(self.api_fields)
            self.zamg.request_timeout = 60.0
            device = await self.zamg.update()
        except ZamgNoDataError as error:
            raise UpdateFailed("No response from API") from error
        except ZamgError as error:
            raise UpdateFailed(f"Invalid response from API: {error}") from error
        self.data = device
        self.data["last_update"] = self.zamg.last_update
        self.data["Name"] = self.zamg.get_station_name
        return device


class ZamgForecastUpdateCoordinator(TimestampDataUpdateCoordinator[NwpForecast]):
    """Class to manage fetching the forecast for the location of a station."""

    config_entry: ZamgConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        entry: ZamgConfigEntry,
        latitude: float,
        longitude: float,
    ) -> None:
        """Initialize the forecast updater."""
        self.client = NwpClient(session=async_get_clientsession(hass))
        self.client.request_timeout = 60.0
        self.latitude = latitude
        self.longitude = longitude
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_forecast",
            update_interval=FORECAST_UPDATE_INTERVAL,
        )

    @override
    async def _async_update_data(self) -> NwpForecast:
        """Fetch the forecast from the GeoSphere Austria NWP API."""
        try:
            return await self.client.get_forecast(
                latitude=self.latitude, longitude=self.longitude
            )
        except ZamgError as error:
            raise UpdateFailed(f"Error fetching forecast: {error}") from error
