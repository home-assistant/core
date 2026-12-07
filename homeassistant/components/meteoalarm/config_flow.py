"""Config flow for the MeteoAlarm integration."""

from collections.abc import Mapping
from typing import Any, override

from meteoalarmapi import ServerError, UnexpectedError, WrongCountry
import probatio

from homeassistant.config_entries import SOURCE_IMPORT, ConfigFlow, ConfigFlowResult
from homeassistant.const import (
    CONF_COUNTRY,
    CONF_LANGUAGE,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_NAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.selector import (
    CountrySelector,
    CountrySelectorConfig,
    LanguageSelector,
    LocationSelector,
    LocationSelectorConfig,
)

from .const import (
    CONF_PREVIOUS_PROVINCES,
    CONF_PROVINCE,
    CONF_PROVINCE_CONFIRMED,
    COUNTRIES,
    DOMAIN,
    ISSUE_PARTIAL_PROVINCE,
)
from .coordinator import MeteoAlarmConfigEntry, create_client

COUNTRY_SELECTOR = CountrySelector(CountrySelectorConfig(countries=list(COUNTRIES)))


def _unique_id(data: Mapping[str, Any]) -> str:
    """Return the unique ID for a region or a location, however it was added.

    A location's point is rounded to about 10 m, so the same pin is one
    location.
    """
    if CONF_PROVINCE in data:
        place = data[CONF_PROVINCE]
    else:
        place = f"{data[CONF_LATITUDE]:.4f}_{data[CONF_LONGITUDE]:.4f}"
    return f"{data[CONF_COUNTRY]}_{place}_{data[CONF_LANGUAGE]}".lower()


def _location_title(hass: HomeAssistant, latitude: float, longitude: float) -> str:
    """Return the title for a location: home's name, or its coordinates.

    The entity ID comes from the title, so it says MeteoAlarm too, as in
    binary_sensor.meteoalarm_home: a place name alone doesn't say what the
    sensor is.
    """
    if (latitude, longitude) == (hass.config.latitude, hass.config.longitude):
        return f"MeteoAlarm {hass.config.location_name}"
    return f"MeteoAlarm {latitude:.4f}, {longitude:.4f}"


def _same_name(first: str, second: str) -> bool:
    """Return whether two region names are the same, ignoring case and spaces."""
    return first.strip().casefold() == second.strip().casefold()


def apply_province(
    hass: HomeAssistant, entry: MeteoAlarmConfigEntry, province: str
) -> bool:
    """Set the region name picked in the repair, confirm it, and reload the entry.

    The old name is kept, so the YAML import doesn't add it again. Returns
    False when another entry already has the new name.
    """
    data = dict(entry.data)
    old = data[CONF_PROVINCE]
    if not _same_name(province, old):
        unique_id = _unique_id({**data, CONF_PROVINCE: province})
        if any(
            other.unique_id == unique_id
            for other in hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != entry.entry_id
        ):
            return False
        data[CONF_PREVIOUS_PROVINCES] = [*data.get(CONF_PREVIOUS_PROVINCES, []), old]
        data[CONF_PROVINCE] = province
        hass.config_entries.async_update_entry(
            entry,
            data={**data, CONF_PROVINCE_CONFIRMED: True},
            unique_id=unique_id,
            # A UI entry titled with its region follows it; an imported one
            # keeps its YAML name, which its entity ID comes from.
            title=(
                province
                if entry.source != SOURCE_IMPORT and entry.title == old
                else entry.title
            ),
        )
    else:
        hass.config_entries.async_update_entry(
            entry, data={**data, CONF_PROVINCE_CONFIRMED: True}
        )
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_PARTIAL_PROVINCE}_{entry.entry_id}")
    hass.config_entries.async_schedule_reload(entry.entry_id)
    return True


class MeteoAlarmConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for MeteoAlarm."""

    VERSION = 1

    async def _async_validate(self, data: dict[str, Any]) -> str | None:
        """Check the country's feed, returning an error key or None."""
        try:
            await create_client(self.hass, data).async_get_alert()
        except WrongCountry:
            return "invalid_country"
        except ServerError, UnexpectedError:
            return "cannot_connect"
        return None

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask whether to get warnings for a location or for a region."""
        return self.async_show_menu(step_id="user", menu_options=["location", "region"])

    def _home_country(self) -> dict[str, str]:
        """Return Home Assistant's country as a suggested value, if MeteoAlarm has it."""
        if (country := self.hass.config.country) in COUNTRIES:
            return {CONF_COUNTRY: country}
        return {}

    def _schema(self, field: str, selector: Any) -> probatio.Schema:
        """Return the form for a location or a region, with country and language."""
        return probatio.Schema(
            {
                probatio.Required(CONF_COUNTRY): COUNTRY_SELECTOR,
                probatio.Required(field): selector,
                probatio.Required(
                    CONF_LANGUAGE, default=self.hass.config.language
                ): LanguageSelector(),
            }
        )

    async def async_step_location(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Get warnings for the areas containing a location, home by default."""
        errors: dict[str, str] = {}

        if user_input is not None:
            location = user_input[CONF_LOCATION]
            # The country selector gives the ISO code; the feed uses a name.
            data = {
                CONF_COUNTRY: COUNTRIES[user_input[CONF_COUNTRY]],
                CONF_LANGUAGE: user_input[CONF_LANGUAGE],
                CONF_LATITUDE: location[CONF_LATITUDE],
                CONF_LONGITUDE: location[CONF_LONGITUDE],
            }
            await self.async_set_unique_id(_unique_id(data))
            self._abort_if_unique_id_configured()

            if error := await self._async_validate(data):
                errors["base"] = error
            else:
                return self.async_create_entry(
                    title=_location_title(
                        self.hass, data[CONF_LATITUDE], data[CONF_LONGITUDE]
                    ),
                    data=data,
                )

        suggested = user_input or {
            **self._home_country(),
            CONF_LOCATION: {
                CONF_LATITUDE: self.hass.config.latitude,
                CONF_LONGITUDE: self.hass.config.longitude,
            },
        }
        return self.async_show_form(
            step_id="location",
            data_schema=self.add_suggested_values_to_schema(
                self._schema(
                    CONF_LOCATION,
                    LocationSelector(LocationSelectorConfig(radius=False)),
                ),
                suggested,
            ),
            errors=errors,
        )

    async def async_step_region(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Get warnings for a region, by its name or EMMA_ID code."""
        errors: dict[str, str] = {}

        if user_input is not None:
            # The country selector gives the ISO code; the feed uses a name.
            data = {
                CONF_COUNTRY: COUNTRIES[user_input[CONF_COUNTRY]],
                CONF_PROVINCE: user_input[CONF_PROVINCE],
                CONF_LANGUAGE: user_input[CONF_LANGUAGE],
            }
            await self.async_set_unique_id(_unique_id(data))
            self._abort_if_unique_id_configured()

            if error := await self._async_validate(data):
                errors["base"] = error
            else:
                return self.async_create_entry(title=data[CONF_PROVINCE], data=data)

        return self.async_show_form(
            step_id="region",
            data_schema=self.add_suggested_values_to_schema(
                self._schema(CONF_PROVINCE, str), user_input or self._home_country()
            ),
            errors=errors,
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import a region from the legacy YAML configuration.

        The entry is titled with the YAML name, so the entity gets the entity
        ID it had in YAML (binary_sensor.meteoalarm by default).
        """
        data = {
            CONF_COUNTRY: import_data[CONF_COUNTRY].lower(),
            CONF_PROVINCE: import_data[CONF_PROVINCE],
            CONF_LANGUAGE: import_data[CONF_LANGUAGE],
        }
        # A partial name already replaced by a whole one through the repair
        for entry in self._async_current_entries(include_ignore=False):
            if (
                entry.data[CONF_COUNTRY] == data[CONF_COUNTRY]
                and _same_name(entry.data[CONF_LANGUAGE], data[CONF_LANGUAGE])
                and any(
                    _same_name(old, data[CONF_PROVINCE])
                    for old in entry.data.get(CONF_PREVIOUS_PROVINCES, [])
                )
            ):
                return self.async_abort(reason="already_configured")

        await self.async_set_unique_id(_unique_id(data))
        self._abort_if_unique_id_configured()

        if error := await self._async_validate(data):
            return self.async_abort(reason=error)

        return self.async_create_entry(title=import_data[CONF_NAME], data=data)
