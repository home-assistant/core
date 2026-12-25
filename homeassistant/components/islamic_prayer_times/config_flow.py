"""Config flow for Islamic Prayer Times integration."""

from typing import Any, override

import probatio

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_LATITUDE, CONF_LOCATION, CONF_LONGITUDE
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.selector import (
    LocationSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.util import dt as dt_util

from .const import (
    CALC_METHODS,
    CONF_ASR_OFFSET,
    CONF_CALC_METHOD,
    CONF_DHUHR_OFFSET,
    CONF_FAJR_ANGLE,
    CONF_FAJR_OFFSET,
    CONF_ISHA_ANGLE,
    CONF_ISHA_CALENDAR_END,
    CONF_ISHA_OFFSET,
    CONF_LAT_ADJ_METHOD,
    CONF_MAGHRIB_ANGLE,
    CONF_MAGHRIB_OFFSET,
    CONF_MIDNIGHT_MODE,
    CONF_MIDNIGHT_OFFSET,
    CONF_OFFSETS,
    CONF_SCHOOL,
    CONF_SUNRISE_OFFSET,
    DEFAULT_CALC_METHOD,
    DEFAULT_FAJR_ANGLE,
    DEFAULT_ISHA_ANGLE,
    DEFAULT_ISHA_CALENDAR_END,
    DEFAULT_LAT_ADJ_METHOD,
    DEFAULT_MIDNIGHT_MODE,
    DEFAULT_SCHOOL,
    DOMAIN,
    ISHA_CALENDAR_ENDS,
    LAT_ADJ_METHODS,
    MIDNIGHT_MODES,
    NAME,
    SCHOOLS,
)
from .coordinator import IslamicPrayerTimesConfigEntry, validate_prayer_options

ANGLE_SELECTOR = NumberSelector(
    NumberSelectorConfig(
        min=0,
        max=30,
        step=0.1,
        unit_of_measurement="°",
        mode=NumberSelectorMode.BOX,
    )
)

OFFSET_SELECTOR = NumberSelector(
    NumberSelectorConfig(
        min=-60,
        max=60,
        step=1,
        unit_of_measurement="min",
        mode=NumberSelectorMode.BOX,
    )
)


OFFSET_KEYS = (
    CONF_FAJR_OFFSET,
    CONF_SUNRISE_OFFSET,
    CONF_DHUHR_OFFSET,
    CONF_ASR_OFFSET,
    CONF_MAGHRIB_OFFSET,
    CONF_ISHA_OFFSET,
    CONF_MIDNIGHT_OFFSET,
)


def _build_offsets_schema(current_offsets: dict[str, Any]) -> probatio.Schema:
    """Build the schema for the prayer time adjustments section."""
    return probatio.Schema(
        {
            probatio.Optional(key, default=current_offsets.get(key, 0)): OFFSET_SELECTOR
            for key in OFFSET_KEYS
        }
    )


class IslamicPrayerFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle the Islamic Prayer config flow."""

    VERSION = 1
    MINOR_VERSION = 2

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: IslamicPrayerTimesConfigEntry,
    ) -> IslamicPrayerOptionsFlowHandler:
        """Get the options flow for this handler."""
        return IslamicPrayerOptionsFlowHandler()

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle a flow initialized by the user."""

        if user_input is not None:
            lat: float = user_input[CONF_LOCATION][CONF_LATITUDE]
            lon: float = user_input[CONF_LOCATION][CONF_LONGITUDE]
            await self.async_set_unique_id(f"{lat}-{lon}")
            self._abort_if_unique_id_configured()

            return self.async_create_entry(
                title=NAME,
                data={
                    CONF_LATITUDE: lat,
                    CONF_LONGITUDE: lon,
                },
            )

        home_location = {
            CONF_LATITUDE: self.hass.config.latitude,
            CONF_LONGITUDE: self.hass.config.longitude,
        }
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema(
                {
                    probatio.Required(
                        CONF_LOCATION, default=home_location
                    ): LocationSelector(),
                }
            ),
        )


class IslamicPrayerOptionsFlowHandler(OptionsFlow):
    """Handle Islamic Prayer client options."""

    def __init__(self) -> None:
        """Initialize options flow."""
        self._options: dict[str, Any] = {}

    def _validate_options(self, options: dict[str, Any]) -> None:
        """Validate that options produce valid, ordered prayer windows."""
        latitude = float(
            self.config_entry.data.get(CONF_LATITUDE, self.hass.config.latitude)
        )
        longitude = float(
            self.config_entry.data.get(CONF_LONGITUDE, self.hass.config.longitude)
        )
        validate_prayer_options(latitude, longitude, options, dt_util.now().date())

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage options."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._options = dict(user_input)
            if self._options.get(CONF_CALC_METHOD) == "custom":
                return await self.async_step_custom()
            if any(self._options.get(CONF_OFFSETS, {}).values()):
                try:
                    self._validate_options(self._options)
                except HomeAssistantError:
                    errors["base"] = "invalid_prayer_times"
            if not errors:
                return self.async_create_entry(title="", data=self._options)

        current_options = (
            user_input if user_input is not None else self.config_entry.options
        )
        current_offsets = current_options.get(CONF_OFFSETS, {})

        options = {
            probatio.Optional(
                CONF_CALC_METHOD,
                default=current_options.get(CONF_CALC_METHOD, DEFAULT_CALC_METHOD),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=CALC_METHODS,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key=CONF_CALC_METHOD,
                )
            ),
            probatio.Optional(
                CONF_LAT_ADJ_METHOD,
                default=current_options.get(
                    CONF_LAT_ADJ_METHOD, DEFAULT_LAT_ADJ_METHOD
                ),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=LAT_ADJ_METHODS,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key=CONF_LAT_ADJ_METHOD,
                )
            ),
            probatio.Optional(
                CONF_MIDNIGHT_MODE,
                default=current_options.get(CONF_MIDNIGHT_MODE, DEFAULT_MIDNIGHT_MODE),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=MIDNIGHT_MODES,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key=CONF_MIDNIGHT_MODE,
                )
            ),
            probatio.Optional(
                CONF_SCHOOL,
                default=current_options.get(CONF_SCHOOL, DEFAULT_SCHOOL),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=SCHOOLS,
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key=CONF_SCHOOL,
                )
            ),
            probatio.Optional(
                CONF_ISHA_CALENDAR_END,
                default=current_options.get(
                    CONF_ISHA_CALENDAR_END, DEFAULT_ISHA_CALENDAR_END
                ),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=list(ISHA_CALENDAR_ENDS),
                    mode=SelectSelectorMode.DROPDOWN,
                    translation_key=CONF_ISHA_CALENDAR_END,
                )
            ),
            probatio.Optional(CONF_OFFSETS): section(
                _build_offsets_schema(current_offsets),
                {"collapsed": not any(current_offsets.values())},
            ),
        }

        return self.async_show_form(
            step_id="init", data_schema=probatio.Schema(options), errors=errors
        )

    async def async_step_custom(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure custom solar depression angles."""
        errors: dict[str, str] = {}
        if user_input is not None:
            merged_options = {**self._options, **user_input}
            try:
                self._validate_options(merged_options)
            except HomeAssistantError:
                if CONF_OFFSETS in user_input:
                    self._options[CONF_OFFSETS] = user_input[CONF_OFFSETS]
                errors["base"] = "invalid_prayer_times"
            else:
                return self.async_create_entry(title="", data=merged_options)

        current_options = (
            user_input if user_input is not None else self.config_entry.options
        )
        schema: dict[probatio.Marker, Any] = {
            probatio.Required(
                CONF_FAJR_ANGLE,
                default=current_options.get(CONF_FAJR_ANGLE, DEFAULT_FAJR_ANGLE),
            ): ANGLE_SELECTOR,
            probatio.Required(
                CONF_ISHA_ANGLE,
                default=current_options.get(CONF_ISHA_ANGLE, DEFAULT_ISHA_ANGLE),
            ): ANGLE_SELECTOR,
            probatio.Optional(
                CONF_MAGHRIB_ANGLE,
                description={
                    "suggested_value": current_options.get(CONF_MAGHRIB_ANGLE)
                },
            ): ANGLE_SELECTOR,
        }
        if errors:
            current_offsets = self._options.get(CONF_OFFSETS, {})
            schema[probatio.Optional(CONF_OFFSETS)] = section(
                _build_offsets_schema(current_offsets),
                {"collapsed": not any(current_offsets.values())},
            )

        return self.async_show_form(
            step_id="custom", data_schema=probatio.Schema(schema), errors=errors
        )
