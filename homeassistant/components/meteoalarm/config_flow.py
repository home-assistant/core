"""Config flow for the MeteoAlarm integration."""

from collections.abc import Mapping
from typing import Any, override

from meteoalarmapi import ServerError, UnexpectedError, WrongCountry
from meteoalarmapi.aio import async_update_geocodes
import probatio

from homeassistant.config_entries import (
    SOURCE_IMPORT,
    SOURCE_RECONFIGURE,
    ConfigFlow,
    ConfigFlowResult,
)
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
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    CountrySelector,
    CountrySelectorConfig,
    LanguageSelector,
    LocationSelector,
    LocationSelectorConfig,
)

from .const import (
    CONF_GEOCODES,
    CONF_PREVIOUS_PROVINCES,
    CONF_PROVINCE,
    CONF_PROVINCE_CONFIRMED,
    COUNTRIES,
    DOMAIN,
    ISSUE_PARTIAL_PROVINCE,
)
from .coordinator import MeteoAlarmConfigEntry, create_client

COUNTRY_SELECTOR = CountrySelector(CountrySelectorConfig(countries=list(COUNTRIES)))
COUNTRY_CODES = {name: code for code, name in COUNTRIES.items()}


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


def _title(hass: HomeAssistant, data: Mapping[str, Any]) -> str:
    """Return the title for a region, or for a location: home or its coordinates."""
    if CONF_PROVINCE in data:
        return str(data[CONF_PROVINCE])
    latitude, longitude = data[CONF_LATITUDE], data[CONF_LONGITUDE]
    if (latitude, longitude) == (hass.config.latitude, hass.config.longitude):
        return f"MeteoAlarm {hass.config.location_name}"
    return f"MeteoAlarm {latitude:.4f}, {longitude:.4f}"


def _outside_country(geocodes: Mapping[str, Any], country: str) -> bool:
    """Return whether a point's areas show it is likely outside a country.

    MeteoAlarm's area outlines leave some countries out and are coarse near
    borders, so this is only the case when the country has areas, the point
    is in some, and none of them is the country's. Areas without these keys,
    from meteoalarmapi before 0.12.0, can't tell.
    """
    countries = geocodes.get("countries", [])
    return (
        country in geocodes.get("covered_countries", [])
        and bool(countries)
        and country not in countries
    )


def _same_name(first: str, second: str) -> bool:
    """Return whether two region names are the same, ignoring case and spaces."""
    return first.strip().casefold() == second.strip().casefold()


def same_region(first: Mapping[str, Any], second: Mapping[str, Any]) -> bool:
    """Return whether both are for the same region, not a location."""
    return (
        CONF_PROVINCE in first
        and CONF_PROVINCE in second
        and first[CONF_COUNTRY] == second[CONF_COUNTRY]
        and _same_name(first[CONF_PROVINCE], second[CONF_PROVINCE])
    )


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

    _location: dict[str, Any]
    _location_input: dict[str, Any] | None = None
    _geocodes: dict[str, Any] | None = None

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

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask whether to change the entry to a location or to a region."""
        # Reused if the location stays the same
        self._geocodes = self._get_reconfigure_entry().data.get(CONF_GEOCODES)
        return self.async_show_menu(
            step_id="reconfigure", menu_options=["location", "region"]
        )

    def _suggested_values(self) -> dict[str, Any]:
        """Return the values to start a form with: the entry's, or home's."""
        values: dict[str, Any] = {
            CONF_LOCATION: {
                CONF_LATITUDE: self.hass.config.latitude,
                CONF_LONGITUDE: self.hass.config.longitude,
            }
        }
        if self.source == SOURCE_RECONFIGURE:
            data = self._get_reconfigure_entry().data
            values[CONF_COUNTRY] = COUNTRY_CODES.get(data[CONF_COUNTRY])
            values[CONF_LANGUAGE] = data[CONF_LANGUAGE]
            if CONF_PROVINCE in data:
                values[CONF_PROVINCE] = data[CONF_PROVINCE]
            else:
                values[CONF_LOCATION] = {
                    CONF_LATITUDE: data[CONF_LATITUDE],
                    CONF_LONGITUDE: data[CONF_LONGITUDE],
                }
        elif (country := self.hass.config.country) in COUNTRIES:
            values[CONF_COUNTRY] = country
        return values

    async def _async_abort_if_configured(self, data: dict[str, Any]) -> None:
        """Abort if another entry already has this region or location."""
        unique_id = _unique_id(data)
        await self.async_set_unique_id(unique_id)
        if (
            self.source != SOURCE_RECONFIGURE
            or self._get_reconfigure_entry().unique_id != unique_id
        ):
            self._abort_if_unique_id_configured()

    def _async_save(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Create the entry for a checked region or location, or update it."""
        title = _title(self.hass, data)
        if self.source != SOURCE_RECONFIGURE:
            return self.async_create_entry(title=title, data=data)

        entry = self._get_reconfigure_entry()
        if same_region(data, entry.data):
            # Still the same region: keep what the repair and updates stored
            data = {**entry.data, **data}
        else:
            ir.async_delete_issue(
                self.hass, DOMAIN, f"{ISSUE_PARTIAL_PROVINCE}_{entry.entry_id}"
            )
        # A title the user or the YAML import chose is kept
        if entry.source == SOURCE_IMPORT or entry.title != _title(
            self.hass, entry.data
        ):
            title = entry.title
        return self.async_update_reload_and_abort(
            entry,
            unique_id=self.unique_id,
            title=title,
            data=data,
        )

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
            await self._async_abort_if_configured(data)

            if (error := await self._async_validate(data)) is None:
                try:
                    # The areas from an earlier try are reused for the same point
                    geocodes = await async_update_geocodes(
                        async_get_clientsession(self.hass),
                        data[CONF_LATITUDE],
                        data[CONF_LONGITUDE],
                        self._geocodes,
                    )
                except ServerError, UnexpectedError:
                    error = "cannot_connect"
                else:
                    self._geocodes = geocodes
                    # Stored, so setup doesn't download the areas again
                    self._location = {**data, CONF_GEOCODES: geocodes}
                    if _outside_country(geocodes, user_input[CONF_COUNTRY]):
                        self._location_input = user_input
                        return await self.async_step_outside_country()
                    return self._async_save(self._location)
            errors["base"] = error

        return self.async_show_form(
            step_id="location",
            data_schema=self.add_suggested_values_to_schema(
                self._schema(
                    CONF_LOCATION,
                    LocationSelector(LocationSelectorConfig(radius=False)),
                ),
                user_input or self._location_input or self._suggested_values(),
            ),
            errors=errors,
        )

    async def async_step_outside_country(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Warn that a location seems to be outside the selected country."""
        return self.async_show_menu(
            step_id="outside_country", menu_options=["location", "add_anyway"]
        )

    async def async_step_add_anyway(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Use a location that seems to be outside the selected country."""
        return self._async_save(self._location)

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
            await self._async_abort_if_configured(data)

            if error := await self._async_validate(data):
                errors["base"] = error
            else:
                return self._async_save(data)

        return self.async_show_form(
            step_id="region",
            data_schema=self.add_suggested_values_to_schema(
                self._schema(CONF_PROVINCE, str), user_input or self._suggested_values()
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
