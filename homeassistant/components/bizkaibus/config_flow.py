"""Config flow for Bizkaibus integration."""

import re
from typing import Any, override

from bizkaibus import (
    BizkaibusAPI,
    BizkaibusConnectionError,
    BizkaibusLanguages,
    BizkaibusParseError,
    BizkaibusStopNotFoundError,
)
import probatio

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ENTITY_NAMESPACE
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import slugify

from .const import (
    CONF_LEGACY_ENTITY_IDS,
    CONF_LINE_IDS,
    CONF_LINES,
    CONF_STOP_ID,
    DOMAIN,
    OLD_CONF_NAME,
    OLD_CONF_ROUTE_ID,
    OLD_CONF_STOP_ID,
)

USER_DATA_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_STOP_ID): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.TEXT)
        )
    }
)


def _normalize_route_ids(route_ids: str | list[str] | None) -> list[str]:
    """Normalize configured route IDs to a list of strings."""
    if route_ids is None:
        return []
    if isinstance(route_ids, str):
        route_ids = [route_ids]

    normalized_route_ids: list[str] = []
    for route_id in route_ids:
        for cleaned_route_id in str(route_id).split(","):
            cleaned_route_id = cleaned_route_id.strip()
            if cleaned_route_id:
                normalized_route_ids.append(cleaned_route_id)

    return list(dict.fromkeys(normalized_route_ids))


def _legacy_entity_id(info: dict[str, Any]) -> str | None:
    """Return the entity ID the legacy YAML sensor was given from its name."""
    if not (name := info.get(OLD_CONF_NAME)):
        return None
    if namespace := info.get(CONF_ENTITY_NAMESPACE):
        name = f"{namespace} {name}"
    return f"{SENSOR_DOMAIN}.{slugify(name)}"


def _lines_schema(line_ids: list[str], lines: dict[str, Any]) -> probatio.Schema:
    """Return the schema for selecting bus lines."""
    options = [
        selector.SelectOptionDict(
            value=line,
            label=f"{line} - {lines[line]}",
        )
        for line in line_ids
    ]

    return probatio.Schema(
        {
            probatio.Required(CONF_LINE_IDS): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options,
                    multiple=True,
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
        }
    )


async def _async_get_lines(
    api: BizkaibusAPI,
) -> tuple[list[str], dict[str, Any]]:
    """Fetch the available lines for a bus stop."""

    try:
        if not await api.test_connection():
            return [], {}

        bizkaibus_lines = await api.get_lines_on_stop()
    except BizkaibusConnectionError:
        return [], {}

    return (
        [line.id for line in bizkaibus_lines],
        {line.id: line.route for line in bizkaibus_lines},
    )


async def _get_title_name(api: BizkaibusAPI, stop_id: str) -> str | None:

    try:
        if not await api.test_connection():
            return None

        timetable = await api.get_timetable()
    except BizkaibusConnectionError:
        return None

    if timetable is None:
        return f"{DOMAIN.capitalize()} {stop_id}"

    return f"{stop_id} {timetable.name if timetable.name is not None else timetable.id}"


class BizkaibusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Bizkaibus."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow state."""
        self._line_ids: list[str] = []
        self._lines: dict[str, Any] = {}
        self._title = ""
        self._stop_id = ""

    @override
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the user step of the config flow."""
        errors: dict[str, str] = {}

        if user_input:
            self._stop_id = user_input[CONF_STOP_ID]

            if not re.fullmatch(r"[0-9]{4}", self._stop_id):
                errors[CONF_STOP_ID] = "invalid_stop_id"
            else:
                await self.async_set_unique_id(self._stop_id)
                self._abort_if_unique_id_configured()

                try:
                    api = await BizkaibusAPI.create(
                        BizkaibusLanguages.ES,
                        self._stop_id,
                        session=async_get_clientsession(self.hass),
                    )

                except BizkaibusStopNotFoundError:
                    errors[CONF_STOP_ID] = "stop_not_found"
                    return self.async_show_form(
                        step_id="user",
                        data_schema=self.add_suggested_values_to_schema(
                            USER_DATA_SCHEMA, user_input
                        ),
                        errors=errors,
                    )
                except BizkaibusConnectionError:
                    errors["base"] = "cannot_connect"
                    return self.async_show_form(
                        step_id="user",
                        data_schema=self.add_suggested_values_to_schema(
                            USER_DATA_SCHEMA, user_input
                        ),
                        errors=errors,
                    )

                except BizkaibusParseError:
                    errors["base"] = "api_parse_error"
                    return self.async_show_form(
                        step_id="user",
                        data_schema=self.add_suggested_values_to_schema(
                            USER_DATA_SCHEMA, user_input
                        ),
                        errors=errors,
                    )

                try:
                    self._line_ids, self._lines = await _async_get_lines(api)
                except BizkaibusParseError:
                    errors["base"] = "api_parse_error"
                    return self.async_show_form(
                        step_id="user",
                        data_schema=self.add_suggested_values_to_schema(
                            USER_DATA_SCHEMA, user_input
                        ),
                        errors=errors,
                    )
                if self._line_ids == []:
                    errors["base"] = "cannot_connect"
                else:
                    try:
                        title = await _get_title_name(api, self._stop_id)
                    except BizkaibusParseError:
                        errors["base"] = "api_parse_error"
                        return self.async_show_form(
                            step_id="user",
                            data_schema=self.add_suggested_values_to_schema(
                                USER_DATA_SCHEMA, user_input
                            ),
                            errors=errors,
                        )
                    if title is None:
                        errors["base"] = "cannot_connect"
                    else:
                        self._title = title
                        return await self.async_step_lines(user_input=user_input)

        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                USER_DATA_SCHEMA, user_input
            ),
            errors=errors,
        )

    async def async_step_lines(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select bus lines."""
        if user_input is not None and CONF_LINE_IDS in user_input:
            return self.async_create_entry(
                title=self._title,
                data={CONF_STOP_ID: self._stop_id},
                options={
                    CONF_LINE_IDS: user_input[CONF_LINE_IDS],
                    CONF_LINES: self._lines,
                },
            )

        return self.async_show_form(
            step_id="lines",
            data_schema=_lines_schema(self._line_ids, self._lines),
        )

    async def async_step_import(self, info: dict[str, Any]) -> ConfigFlowResult:
        """Handle the import step of the config flow."""

        stop_id = info.get(CONF_STOP_ID, info.get(OLD_CONF_STOP_ID))
        if not stop_id:
            return self.async_abort(reason="invalid_stop_id")

        try:
            api = await BizkaibusAPI.create(
                BizkaibusLanguages.ES,
                stop_id,
                session=async_get_clientsession(self.hass),
            )
        except BizkaibusStopNotFoundError:
            return self.async_abort(reason="stop_not_found")
        except BizkaibusConnectionError:
            return self.async_abort(reason="cannot_connect")
        except BizkaibusParseError:
            return self.async_abort(reason="api_parse_error")

        try:
            line_ids, lines = await _async_get_lines(api)
        except BizkaibusParseError:
            return self.async_abort(reason="api_parse_error")
        if line_ids == []:
            return self.async_abort(reason="cannot_connect")

        route_ids = _normalize_route_ids(
            info.get(CONF_LINE_IDS, info.get(OLD_CONF_ROUTE_ID))
        )
        line_ids_set = {str(line_id).strip() for line_id in line_ids}
        route_ids = [
            route_id
            for route_id in dict.fromkeys(route_ids)
            if route_id in line_ids_set
        ]

        if not route_ids:
            return self.async_abort(reason="invalid_line_id")

        # A legacy YAML sensor tracked a single route
        legacy_entity_ids: dict[str, str] = {}
        if legacy_entity_id := _legacy_entity_id(info):
            legacy_entity_ids[route_ids[0]] = legacy_entity_id

        imported_options: dict[str, Any] = {
            CONF_LINE_IDS: route_ids,
            CONF_LINES: {
                route_id: lines[route_id] for route_id in route_ids if route_id in lines
            },
            CONF_LEGACY_ENTITY_IDS: legacy_entity_ids,
        }

        try:
            title = await _get_title_name(api, stop_id)
        except BizkaibusParseError:
            return self.async_abort(reason="api_parse_error")
        if title is None:
            return self.async_abort(reason="cannot_connect")

        existing_entry = next(
            (
                entry
                for entry in self.hass.config_entries.async_entries(DOMAIN)
                if entry.data.get(CONF_STOP_ID) == stop_id
            ),
            None,
        )
        if existing_entry:
            existing_line_ids = existing_entry.options.get(CONF_LINE_IDS, [])
            route_ids = [
                route_id for route_id in route_ids if route_id not in existing_line_ids
            ]

            existing_legacy_entity_ids = existing_entry.options.get(
                CONF_LEGACY_ENTITY_IDS, {}
            )
            merged_legacy_entity_ids = dict(existing_legacy_entity_ids)
            legacy_entity_ids_updated = False
            for route_id, entity_id in legacy_entity_ids.items():
                existing_entity_ids = merged_legacy_entity_ids.get(route_id)
                if isinstance(existing_entity_ids, str):
                    entity_ids = [existing_entity_ids]
                else:
                    entity_ids = list(existing_entity_ids or [])
                if entity_id not in entity_ids:
                    entity_ids.append(entity_id)
                    merged_legacy_entity_ids[route_id] = (
                        entity_ids[0] if len(entity_ids) == 1 else entity_ids
                    )
                    legacy_entity_ids_updated = True

            if not route_ids and not legacy_entity_ids_updated:
                return self.async_abort(reason="already_configured")

            return self.async_update_reload_and_abort(
                existing_entry,
                title=title,
                options={
                    CONF_LINE_IDS: [*existing_line_ids, *route_ids],
                    CONF_LINES: {
                        **existing_entry.options.get(CONF_LINES, {}),
                        **imported_options[CONF_LINES],
                    },
                    CONF_LEGACY_ENTITY_IDS: {
                        **merged_legacy_entity_ids,
                    },
                },
                reason="import_updated",
            )

        await self.async_set_unique_id(stop_id)
        self._abort_if_unique_id_configured()

        return self.async_create_entry(
            title=title,
            data={CONF_STOP_ID: stop_id},
            options=imported_options,
        )
