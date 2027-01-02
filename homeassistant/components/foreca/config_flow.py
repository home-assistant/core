"""Config flow for the Foreca integration."""

from collections.abc import Mapping
import logging
from typing import Any, override

import probatio
from pyforeca import (
    ForecaApiClient,
    ForecaAuthError,
    ForecaError,
    ForecaProductUnavailableError,
    Location,
    Observation,
    format_location,
)

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentry,
    ConfigSubentryData,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    LocationSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_STATION,
    CONF_TRACK_HOME,
    DOMAIN,
    HOME_UNIQUE_ID,
    STATION_CHOICES,
    SUBENTRY_TYPE_LOCATION,
)
from .coordinator import ForecaConfigEntry

_LOGGER = logging.getLogger(__name__)

SIGNUP_URL = "https://business.foreca.com/weather-api/free-weather-api"
STATION_NEAREST = "nearest"


async def _async_check_location(
    hass: HomeAssistant, api_key: str, latitude: float, longitude: float
) -> tuple[dict[str, str], Location | None]:
    """Check a key against a location, returning form errors if any."""
    client = ForecaApiClient(api_key, session=async_get_clientsession(hass))
    location = format_location(lon=longitude, lat=latitude)
    try:
        info = await client.location_info(location)
        await client.current(location)
    except ForecaAuthError, ForecaProductUnavailableError:
        return {"base": "invalid_auth"}, None
    except ForecaError:
        return {"base": "cannot_connect"}, None
    except Exception:
        _LOGGER.exception("Unexpected error validating Foreca API key")
        return {"base": "unknown"}, None
    return {}, info


class ForecaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Foreca."""

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the API key, and check it against the home location."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._async_abort_entries_match({CONF_API_KEY: user_input[CONF_API_KEY]})
            errors, info = await _async_check_location(
                self.hass,
                user_input[CONF_API_KEY],
                self.hass.config.latitude,
                self.hass.config.longitude,
            )
            if not errors:
                return self.async_create_entry(
                    title="Foreca Weather",
                    data={CONF_API_KEY: user_input[CONF_API_KEY]},
                    subentries=[
                        ConfigSubentryData(
                            data={
                                CONF_LATITUDE: self.hass.config.latitude,
                                CONF_LONGITUDE: self.hass.config.longitude,
                            },
                            subentry_type=SUBENTRY_TYPE_LOCATION,
                            title=(info.name if info else None) or "Foreca Weather",
                            unique_id=(
                                f"{self.hass.config.latitude}-"
                                f"{self.hass.config.longitude}"
                            ),
                        )
                    ],
                )

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema({probatio.Required(CONF_API_KEY): str}),
            errors=errors,
            description_placeholders={"signup_url": SIGNUP_URL},
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Handle a rejected API key."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new API key, and check it against the home location."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()
        if user_input is not None:
            if any(
                entry.data[CONF_API_KEY] == user_input[CONF_API_KEY]
                for entry in self._async_current_entries(include_ignore=False)
                if entry.entry_id != reauth_entry.entry_id
            ):
                return self.async_abort(reason="already_configured")
            errors, _ = await _async_check_location(
                self.hass,
                user_input[CONF_API_KEY],
                self.hass.config.latitude,
                self.hass.config.longitude,
            )
            if not errors:
                # The update listener reloads a loaded entry when the key changes
                reload = (
                    not reauth_entry.update_listeners
                    or reauth_entry.data[CONF_API_KEY] == user_input[CONF_API_KEY]
                )
                result = self.async_update_and_abort(
                    reauth_entry,
                    data_updates={CONF_API_KEY: user_input[CONF_API_KEY]},
                )
                if reload:
                    self.hass.config_entries.async_schedule_reload(
                        reauth_entry.entry_id
                    )
                return result

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=probatio.Schema({probatio.Required(CONF_API_KEY): str}),
            errors=errors,
        )

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: ForecaConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the subentry types this integration supports."""
        return {SUBENTRY_TYPE_LOCATION: LocationSubentryFlowHandler}


def _has_location(
    entry: ForecaConfigEntry, subentry: ConfigSubentry, unique_id: str
) -> bool:
    """Return whether another location of the entry has the unique ID."""
    return any(
        other.unique_id == unique_id
        for other in entry.get_subentries_of_type(SUBENTRY_TYPE_LOCATION)
        if other.subentry_id != subentry.subentry_id
    )


class LocationSubentryFlowHandler(ConfigSubentryFlow):
    """Handle adding a location to an existing Foreca entry, and changing one."""

    _stations: dict[str, str | None] | None = None
    _stations_unavailable = False
    _coordinates: tuple[float, float] | None = None

    async def async_step_location(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask for a location to forecast."""
        errors: dict[str, str] = {}
        entry = self._get_entry()
        if user_input is not None:
            latitude = user_input[CONF_LOCATION][CONF_LATITUDE]
            longitude = user_input[CONF_LOCATION][CONF_LONGITUDE]
            unique = f"{latitude}-{longitude}"
            if any(
                subentry.unique_id == unique
                for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_LOCATION)
            ):
                return self.async_abort(reason="already_configured")

            errors, info = await _async_check_location(
                self.hass, entry.data[CONF_API_KEY], latitude, longitude
            )
            if not errors:
                return self.async_create_entry(
                    title=(info.name if info else None) or "Foreca Weather",
                    data={CONF_LATITUDE: latitude, CONF_LONGITUDE: longitude},
                    unique_id=unique,
                )

        return self.async_show_form(
            step_id="location",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_LOCATION,
                        default={
                            CONF_LATITUDE: self.hass.config.latitude,
                            CONF_LONGITUDE: self.hass.config.longitude,
                        },
                    ): LocationSelector()
                }
            ),
            errors=errors,
        )

    async_step_user = async_step_location

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Ask which station to read, and whether the location follows home."""
        entry = self._get_entry()
        subentry = self._get_reconfigure_subentry()
        follows_home = subentry.data.get(CONF_TRACK_HOME, False)
        # A home can move while the form is open. The place stays where the
        # stations were listed, so a chosen station is one near it.
        if self._coordinates is None:
            if follows_home:
                self._coordinates = (
                    self.hass.config.latitude,
                    self.hass.config.longitude,
                )
            else:
                self._coordinates = (
                    subentry.data[CONF_LATITUDE],
                    subentry.data[CONF_LONGITUDE],
                )
        latitude, longitude = self._coordinates

        if self._stations is None:
            client = ForecaApiClient(
                entry.data[CONF_API_KEY], session=async_get_clientsession(self.hass)
            )
            observations: list[Observation] = []
            try:
                observations = await client.observations_latest(
                    format_location(lon=longitude, lat=latitude),
                    stations=STATION_CHOICES,
                )
            except ForecaAuthError:
                return self.async_abort(reason="invalid_auth")
            except ForecaError:
                # Following home works without the list.
                self._stations_unavailable = True
            self._stations = {
                observation.station: observation.distance
                for observation in observations
                if observation.station
            }

        errors: dict[str, str] = {}
        if user_input is not None:
            station = user_input[CONF_STATION]
            if user_input[CONF_TRACK_HOME]:
                if station != STATION_NEAREST:
                    errors[CONF_STATION] = "station_with_track_home"
                # A fixed location may share the home's coordinates: a boat's
                # harbor keeps its forecast when the boat, and the home, leave.
                elif _has_location(entry, subentry, HOME_UNIQUE_ID):
                    errors[CONF_TRACK_HOME] = "already_tracking_home"
                else:
                    errors, _ = await _async_check_location(
                        self.hass,
                        entry.data[CONF_API_KEY],
                        self.hass.config.latitude,
                        self.hass.config.longitude,
                    )
                    if not errors:
                        return self.async_update_and_abort(
                            entry,
                            subentry,
                            data={CONF_TRACK_HOME: True},
                            title=(
                                subentry.title
                                if follows_home
                                else self.hass.config.location_name or "Foreca Weather"
                            ),
                            unique_id=HOME_UNIQUE_ID,
                        )
            else:
                data: dict[str, Any] = {
                    CONF_LATITUDE: latitude,
                    CONF_LONGITUDE: longitude,
                }
                if station != STATION_NEAREST:
                    data[CONF_STATION] = station
                # The station list has shown that the key works for the place.
                if not follows_home and not self._stations_unavailable:
                    return self.async_update_and_abort(entry, subentry, data=data)
                unique = f"{latitude}-{longitude}"
                if _has_location(entry, subentry, unique):
                    return self.async_abort(reason="already_configured")
                errors, info = await _async_check_location(
                    self.hass, entry.data[CONF_API_KEY], latitude, longitude
                )
                if not errors:
                    return self.async_update_and_abort(
                        entry,
                        subentry,
                        data=data,
                        title=(
                            (info.name if info else None) or "Foreca Weather"
                            if follows_home
                            else subentry.title
                        ),
                        unique_id=unique,
                    )

        if self._stations_unavailable:
            errors = {CONF_STATION: "stations_unavailable"} | errors
        chosen = subentry.data.get(CONF_STATION)
        options = [SelectOptionDict(value=STATION_NEAREST, label="Nearest station")]
        options.extend(
            SelectOptionDict(
                value=station, label=f"{station} ({distance})" if distance else station
            )
            for station, distance in self._stations.items()
        )
        if chosen is not None and chosen not in self._stations:
            options.append(SelectOptionDict(value=chosen, label=chosen))
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(CONF_TRACK_HOME): BooleanSelector(),
                        probatio.Required(CONF_STATION): SelectSelector(
                            SelectSelectorConfig(
                                options=options,
                                mode=SelectSelectorMode.DROPDOWN,
                                translation_key=CONF_STATION,
                            )
                        ),
                    }
                ),
                user_input
                or {
                    CONF_TRACK_HOME: follows_home,
                    CONF_STATION: chosen or STATION_NEAREST,
                },
            ),
            errors=errors,
        )
