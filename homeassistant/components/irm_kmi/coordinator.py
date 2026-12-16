"""DataUpdateCoordinator for the IRM KMI integration."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Final, override

from irm_kmi_api import (
    IrmKmiApiClientHa,
    IrmKmiApiError,
    PollenLevel,
    PollenName,
    RadarAnimationData,
    RadarForecast,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    UnitOfVolumetricFlux,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.issue_registry import IssueSeverity, async_create_issue
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    TimestampDataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .const import DOMAIN, OUT_OF_BE_LUX, TIMEZONE
from .data import ProcessedCoordinatorData
from .utils import preferred_language, radar_options

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL: Final = timedelta(minutes=7)
GRACE_PERIOD: Final = 2.5 * UPDATE_INTERVAL

# Belgian and Luxembourgish radar rates are per 10 minutes
MM_PER_HOUR_FACTOR: Final[dict[str | None, float]] = {
    "mm/10min": 6,
}

type IrmKmiConfigEntry = ConfigEntry[IrmKmiRuntimeData]


@dataclass
class IrmKmiRuntimeData:
    """Coordinators of an IRM KMI config entry."""

    weather: IrmKmiCoordinator
    pollen: IrmKmiPollenCoordinator


def _in_mm_per_hour(forecasts: list[RadarForecast]) -> list[RadarForecast]:
    """Convert radar rain rates to mm/h, dropping frames in an unknown unit."""
    converted: list[RadarForecast] = []
    for forecast in forecasts:
        factor = MM_PER_HOUR_FACTOR.get(forecast["unit"])
        if factor is None:
            _LOGGER.debug(
                "Dropping a radar frame reported in unknown unit %s", forecast["unit"]
            )
            continue
        precipitation = forecast["native_precipitation"]
        converted.append(
            {
                **forecast,
                "native_precipitation": None
                if precipitation is None
                else round(precipitation * factor, 2),
                "rain_forecast_max": round(forecast["rain_forecast_max"] * factor, 2),
                "rain_forecast_min": round(forecast["rain_forecast_min"] * factor, 2),
                "unit": UnitOfVolumetricFlux.MILLIMETERS_PER_HOUR,
            }
        )
    return converted


class IrmKmiCoordinator(TimestampDataUpdateCoordinator[ProcessedCoordinatorData]):
    """Coordinator to update data from IRM KMI."""

    config_entry: IrmKmiConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IrmKmiConfigEntry,
        api_client: IrmKmiApiClientHa,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="IRM KMI weather",
            update_interval=UPDATE_INTERVAL,
        )
        self.api = api_client
        self._location = entry.data[CONF_LOCATION]
        # last_update_success_time is also renewed while serving old data
        self._last_api_success_time: datetime | None = None

    def _within_grace(self, last_success: datetime | None) -> bool:
        """Return whether data from the last success may still be served."""
        return (
            last_success is not None and dt_util.utcnow() - last_success < GRACE_PERIOD
        )

    @override
    async def _async_update_data(self) -> ProcessedCoordinatorData:
        """Fetch and process the IRM KMI data."""
        self.api.expire_cache()

        try:
            await self.api.refresh_forecasts_coord(
                {
                    "lat": self._location[CONF_LATITUDE],
                    "long": self._location[CONF_LONGITUDE],
                }
            )

        except IrmKmiApiError as err:
            if self._within_grace(self._last_api_success_time):
                return self.data
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="api_error",
                translation_placeholders={"error": str(err)},
            ) from err

        if self.api.get_city() in OUT_OF_BE_LUX:
            async_create_issue(
                self.hass,
                DOMAIN,
                f"out_of_be_lux_{self.config_entry.unique_id}",
                config_entry_id=self.config_entry.entry_id,
                is_fixable=True,
                issue_domain=DOMAIN,
                severity=IssueSeverity.ERROR,
                translation_key="out_of_be_lux",
                translation_placeholders={"location": self.config_entry.title},
                data={
                    "config_entry_id": str(self.config_entry.entry_id),
                    "location": str(self.config_entry.title),
                },
            )
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="out_of_be_lux",
                translation_placeholders={"location": self.config_entry.title},
            )

        data = await self.process_api_data()
        # Only once processed, so the grace period never serves missing data
        self._last_api_success_time = dt_util.utcnow()
        return data

    async def process_api_data(self) -> ProcessedCoordinatorData:
        """From the API data, create the object that will be used in the entities."""
        tz = await dt_util.async_get_time_zone(TIMEZONE)
        if TYPE_CHECKING:
            assert tz is not None

        lang = preferred_language(self.hass, self.config_entry)
        style, dark_mode = radar_options(self.config_entry)

        animation: RadarAnimationData | None
        try:
            animation = self.api.get_animation_data(tz, lang, style, dark_mode)
        except ValueError:
            animation = None

        return ProcessedCoordinatorData(
            current_weather=self.api.get_current_weather(tz),
            daily_forecast=self.api.get_daily_forecast(tz, lang),
            hourly_forecast=self.api.get_hourly_forecast(tz),
            country=self.api.get_country(),
            warnings=self.api.get_warnings(lang),
            radar_forecast=_in_mm_per_hour(self.api.get_radar_forecast()),
            animation=animation,
        )


class IrmKmiPollenCoordinator(
    DataUpdateCoordinator[dict[PollenName, PollenLevel | None]]
):
    """Coordinator to update the pollen levels from IRM KMI.

    The pollen image is linked from the forecast, so this relies on the forecast
    the weather coordinator refreshed on the shared API client.
    """

    config_entry: IrmKmiConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IrmKmiConfigEntry,
        api_client: IrmKmiApiClientHa,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="IRM KMI pollen",
            update_interval=UPDATE_INTERVAL,
        )
        self._api = api_client

    @override
    async def _async_update_data(self) -> dict[PollenName, PollenLevel | None]:
        """Fetch the pollen levels."""
        try:
            return await self._api.get_pollen()
        except IrmKmiApiError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="api_error",
                translation_placeholders={"error": str(err)},
            ) from err
