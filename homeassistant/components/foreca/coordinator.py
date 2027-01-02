"""Data update coordinators for the Foreca integration."""

from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Any, Literal, override

from pyforeca import (
    AirQualityForecast,
    CurrentWeather,
    DailyForecast,
    ForecaApiClient,
    ForecaAuthError,
    ForecaError,
    ForecaProductUnavailableError,
    HourlyForecast,
    Observation,
    format_location,
)

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, EVENT_CORE_CONFIG_UPDATE
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.location import distance

from .const import (
    CONF_STATION,
    CONF_TRACK_HOME,
    DAILY_PERIODS,
    DOMAIN,
    HOME_MOVE_DISTANCE,
    HOME_SETTLE_TIME,
    HOURLY_PERIODS,
    STATION_CHOICES,
    UPDATE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)


type ForecaConfigEntry = ConfigEntry[dict[str, ForecaLocationCoordinators]]


def home_location(hass: HomeAssistant) -> str:
    """Return Home Assistant's home location in the form the Foreca API takes."""
    return format_location(lon=hass.config.longitude, lat=hass.config.latitude)


@dataclass(slots=True)
class ForecaWeatherData:
    """Weather data returned by the Foreca API."""

    current: CurrentWeather
    hourly: list[HourlyForecast]
    daily: list[DailyForecast]


class ForecaCoordinator[DataT](DataUpdateCoordinator[DataT]):
    """Base class for the coordinators of one Foreca location."""

    config_entry: ForecaConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ForecaConfigEntry,
        subentry: ConfigSubentry,
        client: ForecaApiClient,
        name: str,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=name,
            update_interval=UPDATE_INTERVAL,
            config_entry=entry,
        )
        self.client = client
        if subentry.data.get(CONF_TRACK_HOME):
            self.location = home_location(hass)
        else:
            self.location = format_location(
                lon=subentry.data[CONF_LONGITUDE], lat=subentry.data[CONF_LATITUDE]
            )
        self.device_info = DeviceInfo(
            identifiers={(DOMAIN, subentry.subentry_id)},
            name=subentry.title,
            manufacturer="Foreca",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_refresh_if_used(self) -> None:
        """Refresh the data if an entity uses it."""
        if self._listeners:
            await self.async_refresh()


class ForecaUpdateCoordinator(ForecaCoordinator[ForecaWeatherData]):
    """Class to manage fetching the Foreca forecast for one location."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ForecaConfigEntry,
        subentry: ConfigSubentry,
        client: ForecaApiClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(hass, entry, subentry, client, f"{DOMAIN} {subentry.title}")

    @override
    async def _async_update_data(self) -> ForecaWeatherData:
        """Fetch data from the Foreca API."""
        location = self.location
        try:
            current = await self.client.current(location, rounding=0)
            hourly = await self.client.forecast_hourly(
                location, periods=HOURLY_PERIODS, dataset="full", rounding=0
            )
            daily = await self.client.forecast_daily(
                location,
                periods=DAILY_PERIODS,
                dataset="full",
                rounding=0,
                ensemble=True,
            )
        except (ForecaAuthError, ForecaProductUnavailableError) as err:
            raise ConfigEntryAuthFailed(
                f"The Foreca API rejected the API key: {err}"
            ) from err
        except ForecaError as err:
            raise UpdateFailed(
                f"Error communicating with the Foreca API: {err}"
            ) from err

        return ForecaWeatherData(current=current, hourly=hourly, daily=daily)


class ForecaObservationCoordinator(ForecaCoordinator[Observation | None]):
    """Class to manage fetching the nearest station's observation for one location."""

    _name_suffix = "observation"
    _precipitation: Literal["hourly", "latest"] = "hourly"

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ForecaConfigEntry,
        subentry: ConfigSubentry,
        client: ForecaApiClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            entry,
            subentry,
            client,
            f"{DOMAIN} {subentry.title} {self._name_suffix}",
        )
        self.station: str | None = subentry.data.get(CONF_STATION)

    @override
    async def _async_update_data(self) -> Observation | None:
        """Fetch the latest observation, or None where no station reports nearby.

        Without a chosen station, the API's closest pick is used.
        """
        try:
            if self.station is None:
                return await self.client.observation_latest(
                    self.location, precipitation=self._precipitation, rounding=0
                )
            observations = await self.client.observations_latest(
                self.location,
                stations=STATION_CHOICES,
                precipitation=self._precipitation,
                rounding=0,
            )
        except ForecaError as err:
            raise UpdateFailed(
                f"Error communicating with the Foreca API: {err}"
            ) from err
        for observation in observations:
            if observation.station == self.station:
                return observation
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="station_not_reporting",
            translation_placeholders={"station": self.station},
        )


class ForecaPrecipitationTotalsCoordinator(ForecaObservationCoordinator):
    """Class to manage fetching the nearest station's own precipitation totals."""

    _name_suffix = "precipitation totals"
    _precipitation = "latest"


class ForecaAirQualityCoordinator(ForecaCoordinator[AirQualityForecast | None]):
    """Class to manage fetching the current air quality for one location."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ForecaConfigEntry,
        subentry: ConfigSubentry,
        client: ForecaApiClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass, entry, subentry, client, f"{DOMAIN} {subentry.title} air quality"
        )

    @override
    async def _async_update_data(self) -> AirQualityForecast | None:
        """Fetch the air quality for the hour in progress.

        The first step of the hourly air quality forecast is the current hour.
        """
        try:
            hours = await self.client.air_quality_hourly(self.location, periods=1)
        except ForecaError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="air_quality_update_error",
            ) from err
        return hours[0] if hours else None


@dataclass(slots=True)
class ForecaLocationCoordinators:
    """The coordinators of one Foreca location."""

    weather: ForecaUpdateCoordinator
    observation: ForecaObservationCoordinator
    air_quality: ForecaAirQualityCoordinator
    precipitation_totals: ForecaPrecipitationTotalsCoordinator

    @callback
    def async_follow_home(self, hass: HomeAssistant) -> CALLBACK_TYPE:
        """Move the location with Home Assistant's home location.

        A home on the move reports many positions. The weather is fetched for
        the one it settles on, so the positions on the way cost no requests;
        the regular updates use the latest position meanwhile. Shifts that stay
        within HOME_MOVE_DISTANCE neither start nor delay a refresh.
        """
        coordinators: tuple[ForecaCoordinator[Any], ...] = (
            self.weather,
            self.observation,
            self.air_quality,
            self.precipitation_totals,
        )
        cancel_refresh: CALLBACK_TYPE | None = None
        followed: tuple[float, float] | None = None
        moves = 0

        async def refresh(_now: datetime) -> None:
            nonlocal cancel_refresh
            cancel_refresh = None
            settled = moves
            for coordinator in coordinators:
                # A home that moved again gets its own refresh once it settles.
                if moves != settled:
                    return
                await coordinator.async_refresh_if_used()

        @callback
        def home_changed(_event: Event | None = None) -> None:
            nonlocal cancel_refresh, followed, moves
            home = (hass.config.latitude, hass.config.longitude)
            location = home_location(hass)
            if all(coordinator.location == location for coordinator in coordinators):
                followed = followed or home
                return
            for coordinator in coordinators:
                coordinator.location = location
            if followed is not None:
                moved = distance(*followed, *home)
                if moved is not None and moved < HOME_MOVE_DISTANCE:
                    return
            followed = home
            moves += 1
            if cancel_refresh is not None:
                cancel_refresh()
            cancel_refresh = async_call_later(hass, HOME_SETTLE_TIME, refresh)

        unsubscribe = hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, home_changed)
        # The home can move during setup, before this listener exists.
        home_changed()

        @callback
        def stop() -> None:
            unsubscribe()
            if cancel_refresh is not None:
                cancel_refresh()

        return stop
