"""Config flow for the De Lijn integration."""

from typing import Any, override

import probatio
from pydelijn import (
    DeLijnAuthError,
    DeLijnClient,
    DeLijnConnectionError,
    DeLijnError,
    DeLijnNotFoundError,
    Stop,
)

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryData,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_LATITUDE,
    CONF_LOCATION,
    CONF_LONGITUDE,
    CONF_STOP,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    LocationSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from . import DeLijnConfigEntry
from .const import (
    CONF_NEXT_DEPARTURE,
    CONF_NUMBER_OF_DEPARTURES,
    CONF_STOP_ID,
    CONF_STOP_NUMBER,
    DEFAULT_NUMBER_OF_DEPARTURES,
    DOMAIN,
    INTEGRATION_TITLE,
    LOGGER,
    SUBENTRY_TYPE_STOP,
)

MAX_SEARCH_RESULTS = 10

# Brussels-North station: a fixed public location used to validate the API
# key so the user's home coordinates are never sent just to test a credential.
VALIDATION_LATITUDE = 50.8605
VALIDATION_LONGITUDE = 4.3611


def _stop_title(stop: Stop) -> str:
    """Return the display title for a stop."""
    if stop.municipality:
        return f"{stop.name}, {stop.municipality}"
    return stop.name


def _stop_label(stop: Stop) -> str:
    """Return the select option label for a stop."""
    label = f"{_stop_title(stop)} ({stop.number})"
    if stop.distance is not None:
        label += f" - {stop.distance} m"
    return label


@callback
def _configured_stops(hass: HomeAssistant) -> set[str]:
    """Return the stop numbers configured on any De Lijn entry.

    Sensor unique IDs are based on the stop number only, so a stop can only
    be configured once, no matter which account has it.
    """
    return {
        subentry.data[CONF_STOP_NUMBER]
        for entry in hass.config_entries.async_entries(DOMAIN)
        for subentry in entry.get_subentries_of_type(SUBENTRY_TYPE_STOP)
    }


class DeLijnConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for De Lijn."""

    VERSION = 1

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(
        cls, config_entry: DeLijnConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return subentries supported by this integration."""
        return {SUBENTRY_TYPE_STOP: StopSubentryFlowHandler}

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step: collect and validate the API key."""
        errors: dict[str, str] = {}

        if user_input is not None:
            api_key = user_input[CONF_API_KEY]
            self._async_abort_entries_match({CONF_API_KEY: api_key})
            client = DeLijnClient(api_key, async_get_clientsession(self.hass))
            try:
                await client.get_stops_near(
                    VALIDATION_LATITUDE, VALIDATION_LONGITUDE, max_results=1
                )
            except DeLijnAuthError:
                errors["base"] = "invalid_auth"
            except DeLijnConnectionError:
                errors["base"] = "cannot_connect"
            except DeLijnError:
                LOGGER.exception("Unexpected error validating the De Lijn API key")
                errors["base"] = "unknown"
            else:
                return self.async_create_entry(
                    title=INTEGRATION_TITLE, data={CONF_API_KEY: api_key}
                )

        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema({probatio.Required(CONF_API_KEY): str}),
            errors=errors,
        )

    @callback
    def _async_create_stop_issue(self, translation_key: str, stop_id: str) -> None:
        """Create a repair issue for a YAML stop that was not imported."""
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            f"{translation_key}_{stop_id}",
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
            translation_placeholders={
                "integration_title": INTEGRATION_TITLE,
                "stop_id": stop_id,
            },
        )

    async def async_step_import(self, import_data: dict[str, Any]) -> ConfigFlowResult:
        """Import the YAML configuration of the sensor platform."""
        api_key = import_data[CONF_API_KEY]
        imported_stops = _configured_stops(self.hass)

        if any(
            entry.data[CONF_API_KEY] == api_key
            for entry in self._async_current_entries()
        ):
            for departure in import_data[CONF_NEXT_DEPARTURE]:
                if (stop_id := departure[CONF_STOP_ID]) not in imported_stops:
                    self._async_create_stop_issue(
                        "deprecated_yaml_import_issue_stop_not_imported", stop_id
                    )
            return self.async_abort(reason="already_configured")

        client = DeLijnClient(api_key, async_get_clientsession(self.hass))
        subentries: list[ConfigSubentryData] = []

        for departure in import_data[CONF_NEXT_DEPARTURE]:
            stop_id = departure[CONF_STOP_ID]
            try:
                stop = await client.get_stop(stop_id)
            except DeLijnNotFoundError:
                self._async_create_stop_issue(
                    "deprecated_yaml_import_issue_invalid_stop", stop_id
                )
                continue
            except DeLijnAuthError:
                return self.async_abort(reason="invalid_auth")
            except DeLijnConnectionError:
                return self.async_abort(reason="cannot_connect")
            except DeLijnError:
                LOGGER.exception("Unexpected error importing De Lijn stop %s", stop_id)
                return self.async_abort(reason="unknown")

            if stop.number in imported_stops:
                continue
            imported_stops.add(stop.number)
            subentries.append(
                ConfigSubentryData(
                    data={
                        CONF_STOP_NUMBER: stop.number,
                        CONF_NUMBER_OF_DEPARTURES: departure[CONF_NUMBER_OF_DEPARTURES],
                    },
                    subentry_type=SUBENTRY_TYPE_STOP,
                    title=_stop_title(stop),
                    unique_id=stop.number,
                )
            )

        return self.async_create_entry(
            title=INTEGRATION_TITLE,
            data={CONF_API_KEY: api_key},
            subentries=subentries,
        )


class StopSubentryFlowHandler(ConfigSubentryFlow):
    """Handle adding a De Lijn stop."""

    def __init__(self) -> None:
        """Initialize the subentry flow."""
        self._search_results: list[Stop] = []
        self._number_of_departures = DEFAULT_NUMBER_OF_DEPARTURES

    @callback
    def _async_create_stop(self, stop: Stop) -> SubentryFlowResult:
        """Create the subentry for a stop."""
        if stop.number in _configured_stops(self.hass):
            return self.async_abort(reason="already_configured")
        return self.async_create_entry(
            title=_stop_title(stop),
            data={
                CONF_STOP_NUMBER: stop.number,
                CONF_NUMBER_OF_DEPARTURES: self._number_of_departures,
            },
            unique_id=stop.number,
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Look up a stop by number, by name or near a location.

        Without a stop number or name, stops near the picked location are
        searched, or near the Home Assistant location if none is picked.
        """
        errors: dict[str, str] = {}

        if user_input is not None:
            self._number_of_departures = user_input[CONF_NUMBER_OF_DEPARTURES]
            query = user_input.get(CONF_STOP, "").strip()
            client = DeLijnClient(
                self._get_entry().data[CONF_API_KEY],
                async_get_clientsession(self.hass),
            )
            try:
                if query.isdigit():
                    stops = [await client.get_stop(query)]
                elif query:
                    stops = await client.search_stops(
                        query, max_results=MAX_SEARCH_RESULTS
                    )
                else:
                    location = user_input.get(
                        CONF_LOCATION,
                        {
                            CONF_LATITUDE: self.hass.config.latitude,
                            CONF_LONGITUDE: self.hass.config.longitude,
                        },
                    )
                    stops = await client.get_stops_near(
                        location[CONF_LATITUDE],
                        location[CONF_LONGITUDE],
                        max_results=MAX_SEARCH_RESULTS,
                    )
            except DeLijnNotFoundError:
                errors["base"] = "invalid_stop"
            except DeLijnAuthError as err:
                LOGGER.error("De Lijn rejected the API key: %s", err)
                errors["base"] = "invalid_auth"
            except DeLijnConnectionError as err:
                LOGGER.error("Error connecting to the De Lijn API: %s", err)
                errors["base"] = "cannot_connect"
            except DeLijnError:
                LOGGER.exception("Unexpected error looking up De Lijn stops")
                errors["base"] = "unknown"
            else:
                if not stops:
                    errors["base"] = "no_results"
                elif query.isdigit():
                    return self._async_create_stop(stops[0])
                else:
                    self._search_results = stops
                    return await self.async_step_pick()

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Optional(CONF_STOP): str,
                        probatio.Required(
                            CONF_NUMBER_OF_DEPARTURES,
                            default=DEFAULT_NUMBER_OF_DEPARTURES,
                        ): probatio.All(
                            NumberSelector(
                                NumberSelectorConfig(
                                    min=1, max=20, mode=NumberSelectorMode.BOX
                                )
                            ),
                            probatio.Coerce(int),
                        ),
                        probatio.Optional(CONF_LOCATION): LocationSelector(),
                    }
                ),
                user_input,
            ),
            errors=errors,
        )

    async def async_step_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick a stop from the search results."""
        if user_input is not None:
            # Search results lack the municipality, so look the stop up by number.
            return await self.async_step_user(
                {
                    CONF_STOP: user_input[CONF_STOP],
                    CONF_NUMBER_OF_DEPARTURES: self._number_of_departures,
                }
            )

        return self.async_show_form(
            step_id="pick",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_STOP): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(
                                    value=stop.number, label=_stop_label(stop)
                                )
                                for stop in self._search_results
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )
