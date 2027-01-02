"""Config flow for the Google Air Quality integration."""

import logging
from typing import Any, override

from google_air_quality_api.api import GoogleAirQualityApi
from google_air_quality_api.exceptions import (
    GoogleAirQualityApiError,
    InvalidCustomLAQIConfigurationError,
)
from google_air_quality_api.mapping import AQICategoryMapping
import probatio

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_COUNTRY,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import SectionConfig, section
from homeassistant.helpers.selector import (
    CountrySelector,
    LocationSelector,
    LocationSelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    CONF_ENABLE_CUSTOM_LAQI,
    CONF_REFERRER,
    CUSTOM_LAQI,
    CUSTOM_LOCAL_AQI_OPTIONS,
    DOMAIN,
    SECTION_API_KEY_OPTIONS,
)
from .coordinator import GoogleAirQualityConfigEntry, create_api

_LOGGER = logging.getLogger(__name__)
AIR_QUALITY_COVERAGE_URL = (
    "https://developers.google.com/maps/documentation/air-quality/coverage"
)

STEP_USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(probatio.Secret(CONF_API_KEY)): str,
        probatio.Optional(SECTION_API_KEY_OPTIONS): section(
            probatio.Schema({probatio.Optional(CONF_REFERRER): str}),
            SectionConfig(collapsed=True),
        ),
    }
)


async def _validate_input(
    user_input: dict[str, Any],
    api: GoogleAirQualityApi,
    errors: dict[str, str],
    description_placeholders: dict[str, str],
) -> bool:
    try:
        custom_options = user_input.get(CUSTOM_LOCAL_AQI_OPTIONS) or {}
        enable_custom_laqi = custom_options.get(CONF_ENABLE_CUSTOM_LAQI)

        if enable_custom_laqi:
            country = custom_options.get(CONF_COUNTRY)
            custom_laqi = custom_options.get(CUSTOM_LAQI)

            # When custom LAQI is enabled, both country and custom_laqi must be provided
            if not country or not custom_laqi:
                errors[CUSTOM_LOCAL_AQI_OPTIONS] = "missing_custom_laqi_options"
                return False

            await api.async_get_current_conditions(
                lat=user_input[CONF_LOCATION][CONF_LATITUDE],
                lon=user_input[CONF_LOCATION][CONF_LONGITUDE],
                region_code=country,
                custom_local_aqi=custom_laqi,
            )
        else:
            await api.async_get_current_conditions(
                lat=user_input[CONF_LOCATION][CONF_LATITUDE],
                lon=user_input[CONF_LOCATION][CONF_LONGITUDE],
            )
    except InvalidCustomLAQIConfigurationError:
        errors["base"] = "mismatch_country_and_laqi"
    except GoogleAirQualityApiError as err:
        errors["base"] = "cannot_connect"
        description_placeholders["error_message"] = str(err)
    except Exception:
        _LOGGER.exception("Unexpected exception")
        errors["base"] = "unknown"
    else:
        return True
    return False


def _location_schema(hass: HomeAssistant) -> probatio.Schema:
    """Return the schema for a location with default values from the hass config."""
    return probatio.Schema(
        {
            probatio.Required(
                CONF_LOCATION,
                default={
                    CONF_LATITUDE: hass.config.latitude,
                    CONF_LONGITUDE: hass.config.longitude,
                },
            ): LocationSelector(LocationSelectorConfig(radius=False)),
            probatio.Optional(CUSTOM_LOCAL_AQI_OPTIONS): section(
                probatio.Schema(
                    {
                        probatio.Required(CONF_ENABLE_CUSTOM_LAQI, default=False): bool,
                        probatio.Optional(
                            CONF_COUNTRY, default=hass.config.country
                        ): CountrySelector(),
                        probatio.Optional(CUSTOM_LAQI): SelectSelector(
                            SelectSelectorConfig(
                                options=sorted(
                                    AQICategoryMapping.get_all_laq_indices()
                                ),
                                mode=SelectSelectorMode.DROPDOWN,
                            )
                        ),
                    }
                ),
                SectionConfig(collapsed=True),
            ),
        }
    )


def _location_title(hass: HomeAssistant, location: dict[str, float]) -> str:
    """Return the title for a location, using the home name when it matches home."""
    if (
        abs(location[CONF_LATITUDE] - hass.config.latitude) <= 1e-4
        and abs(location[CONF_LONGITUDE] - hass.config.longitude) <= 1e-4
    ):
        return hass.config.location_name
    return f"{location[CONF_LATITUDE]:.5f}, {location[CONF_LONGITUDE]:.5f}"


def _is_location_already_configured(
    hass: HomeAssistant, new_data: dict[str, float], epsilon: float = 1e-4
) -> bool:
    """Check if the location is already configured."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        for subentry in entry.subentries.values():
            # A more accurate way is to use the haversine formula, but for simplicity
            # we use a simple distance check. The epsilon value is small anyway.
            # This is mostly to capture cases where the user
            # has slightly moved the location pin.
            if (
                abs(subentry.data[CONF_LATITUDE] - new_data[CONF_LATITUDE]) <= epsilon
                and abs(subentry.data[CONF_LONGITUDE] - new_data[CONF_LONGITUDE])
                <= epsilon
            ):
                return True
    return False


def _is_location_name_already_configured(
    entry: GoogleAirQualityConfigEntry, new_data: str
) -> bool:
    """Check if the location name is already configured in the entry."""
    for subentry in entry.subentries.values():
        if subentry.title.lower() == new_data.lower():
            return True
    return False


class GoogleAirQualityConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Google AirQuality."""

    VERSION = 1

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        description_placeholders: dict[str, str] = {
            "api_key_url": "https://developers.google.com/maps/documentation/air-quality/get-api-key",
            "air_quality_coverage_url": AIR_QUALITY_COVERAGE_URL,
            "restricting_api_keys_url": "https://developers.google.com/maps/api-security-best-practices#restricting-api-keys",
        }
        if user_input is not None:
            api_key = user_input[CONF_API_KEY]
            referrer = user_input.get(SECTION_API_KEY_OPTIONS, {}).get(CONF_REFERRER)
            self._async_abort_entries_match({CONF_API_KEY: api_key})
            if _is_location_already_configured(self.hass, user_input[CONF_LOCATION]):
                return self.async_abort(reason="already_configured")
            location = user_input[CONF_LOCATION]
            api = create_api(self.hass, api_key, referrer)
            if await _validate_input(user_input, api, errors, description_placeholders):
                subentry_data = dict(location)
                custom_opts = user_input.get(CUSTOM_LOCAL_AQI_OPTIONS)
                if custom_opts and custom_opts.get(CONF_ENABLE_CUSTOM_LAQI):
                    subentry_data[CUSTOM_LOCAL_AQI_OPTIONS] = custom_opts
                return self.async_create_entry(
                    title="Google Air Quality",
                    data={
                        CONF_API_KEY: api_key,
                        CONF_REFERRER: referrer,
                    },
                    subentries=[
                        {
                            "subentry_type": "location",
                            "data": subentry_data,
                            "title": _location_title(self.hass, location),
                            "unique_id": None,
                        },
                    ],
                )
        else:
            user_input = {}
        data_schema = STEP_USER_DATA_SCHEMA.extend(_location_schema(self.hass))
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(data_schema, user_input),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: GoogleAirQualityConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this integration."""
        return {"location": LocationSubentryFlowHandler}


class LocationSubentryFlowHandler(ConfigSubentryFlow):
    """Handle a subentry flow for location."""

    def __init__(self) -> None:
        """Initialize the subentry flow."""
        self._needs_reload = False

    @callback
    @override
    def async_remove(self) -> None:
        """Reload the entry if this flow saved a subentry to a non-loaded entry."""
        if not self._needs_reload:
            return
        self.hass.config_entries.async_schedule_reload(self.handler[0])

    def _get_location_schema(self) -> probatio.Schema:
        """Return the schema for a location with a name, for the subentry flow."""
        return probatio.Schema(
            {
                probatio.Required(
                    CONF_NAME, default=self.hass.config.location_name
                ): str,
            }
        ).extend(_location_schema(self.hass))

    async def async_step_location(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> SubentryFlowResult:
        """Handle the location step."""
        entry = self._get_entry()
        if entry.disabled_by:
            return self.async_abort(reason="entry_disabled")
        if not entry.state.recoverable:
            return self.async_abort(reason="entry_not_ready")

        errors: dict[str, str] = {}
        description_placeholders: dict[str, str] = {
            "air_quality_coverage_url": AIR_QUALITY_COVERAGE_URL
        }
        if user_input is not None:
            if _is_location_already_configured(self.hass, user_input[CONF_LOCATION]):
                errors["base"] = "location_already_configured"
            if _is_location_name_already_configured(entry, user_input[CONF_NAME]):
                errors["base"] = "location_name_already_configured"
            if errors:
                return self.async_show_form(
                    step_id="location",
                    data_schema=self.add_suggested_values_to_schema(
                        self._get_location_schema(), user_input
                    ),
                    errors=errors,
                    description_placeholders=description_placeholders,
                )
            if entry.state is ConfigEntryState.LOADED:
                api = entry.runtime_data.api
            else:
                api = create_api(
                    self.hass,
                    entry.data[CONF_API_KEY],
                    entry.data.get(CONF_REFERRER),
                )
            if await _validate_input(user_input, api, errors, description_placeholders):
                # The entry may have been disabled, become non-recoverable, or
                # been removed while validation was in flight, so re-check
                # before mutating it.
                if entry.disabled_by:
                    return self.async_abort(reason="entry_disabled")
                if (
                    not entry.state.recoverable
                    or self.hass.config_entries.async_get_entry(self._entry_id) is None
                ):
                    return self.async_abort(reason="entry_not_ready")
                data = dict(user_input[CONF_LOCATION])
                custom_options = user_input.get(CUSTOM_LOCAL_AQI_OPTIONS)
                if custom_options and custom_options.get(CONF_ENABLE_CUSTOM_LAQI):
                    data[CUSTOM_LOCAL_AQI_OPTIONS] = custom_options
                # Non-loaded entries have no reload listener. Decide now, since
                # the commit's listener-driven reload transiently removes the
                # listener; async_remove runs only after the subentry is saved.
                self._needs_reload = not entry.update_listeners
                return self.async_create_entry(
                    title=user_input[CONF_NAME],
                    data=data,
                )
        else:
            user_input = {}
        return self.async_show_form(
            step_id="location",
            data_schema=self.add_suggested_values_to_schema(
                self._get_location_schema(), user_input
            ),
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async_step_user = async_step_location
