"""LLM tools for the zone integration."""

from typing import Any, override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.const import (
    ATTR_ICON,
    CONF_ICON,
    CONF_ID,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_NAME,
    CONF_RADIUS,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from .const import CONF_PASSIVE, DATA_ZONE, DOMAIN, ZoneEntityStateAttribute

_ZONE_SETTINGS = {
    probatio.Optional(
        CONF_RADIUS, description="The radius of the zone in meters."
    ): probatio.All(probatio.Coerce(float), probatio.Range(min=0)),
    probatio.Optional(
        CONF_PASSIVE,
        description=(
            "A passive zone is only used in automations. Persons and device "
            "trackers never get it as their state."
        ),
    ): bool,
    probatio.Optional(CONF_ICON, description="The icon, like 'mdi:briefcase'."): (
        probatio.All(str, cv.icon)
    ),
}
_LATITUDE = probatio.All(probatio.Coerce(float), probatio.Range(min=-90, max=90))
_LONGITUDE = probatio.All(probatio.Coerce(float), probatio.Range(min=-180, max=180))


def _stored_zone_ids(hass: HomeAssistant) -> dict[str, str]:
    """Return the entity_id of each zone made in the UI, with its zone ID."""
    ent_reg = er.async_get(hass)
    return {
        entity_id: zone_id
        for zone_id in hass.data[DATA_ZONE].storage_collection.data
        if (entity_id := ent_reg.async_get_entity_id(DOMAIN, DOMAIN, zone_id))
    }


def _get_zone_id(hass: HomeAssistant, entity_id: str) -> str:
    """Return the zone ID of a zone made in the UI."""
    if zone_id := _stored_zone_ids(hass).get(entity_id):
        return zone_id
    if (zone := hass.data[DATA_ZONE].component.get_entity(entity_id)) is None:
        raise HomeAssistantError(f"Zone '{entity_id}' not found.")
    # A YAML zone named Home replaces the home zone, which is the only other
    # editable zone.
    if zone.editable:
        raise HomeAssistantError(
            "The home zone follows the location of the home. Use "
            "config__update_core_config to change it."
        )
    raise HomeAssistantError(
        f"Zone '{entity_id}' comes from configuration.yaml and cannot be changed."
    )


def _format_zone(state: State, item: dict[str, Any] | None) -> JsonObjectType:
    """Format a zone for LLM consumption.

    A zone made in the UI has an item with its stored settings. The update tool
    changes the stored name and icon, which a name or an icon set on the entity
    hides in the state.
    """
    attributes = state.attributes
    zone: JsonObjectType = {
        "entity_id": state.entity_id,
        "name": item[CONF_NAME] if item else state.name,
        "latitude": attributes[EntityStateAttribute.LATITUDE],
        "longitude": attributes[EntityStateAttribute.LONGITUDE],
        "radius": attributes[ZoneEntityStateAttribute.RADIUS],
        "passive": attributes[ZoneEntityStateAttribute.PASSIVE],
        "persons": list[JsonValueType](attributes[ZoneEntityStateAttribute.PERSONS]),
        "editable": item is not None,
    }
    if icon := item.get(CONF_ICON) if item else attributes.get(ATTR_ICON):
        zone["icon"] = icon
    return zone


def _format_stored_zone(entity_id: str | None, item: dict[str, Any]) -> JsonObjectType:
    """Format the settings of a zone made in the UI."""
    zone: JsonObjectType = {"entity_id": entity_id}
    zone.update({key: value for key, value in item.items() if key != CONF_ID})
    return zone


class ListZonesTool(Tool):
    """LLM Tool to list the zones."""

    name = "zone__list_zones"
    title = "List zones"
    description = (
        "List the zones, sorted by name, with their location, radius in meters, and "
        "the persons in each zone. A zone that is disabled, or that is enabled "
        "again but not loaded until Home Assistant restarts, has no persons. Only "
        "editable zones can be changed with the zone tools. The home zone follows "
        "the location of the home in the core config. Other zones that are not "
        "editable come from configuration.yaml."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the zones."""
        stored = _stored_zone_ids(hass)
        zone_data = hass.data[DATA_ZONE]
        ent_reg = er.async_get(hass)
        # Skip the placeholder state of a zone that is not loaded.
        zones = [
            _format_zone(
                state,
                zone_data.storage_collection.data[stored[state.entity_id]]
                if state.entity_id in stored
                else None,
            )
            for state in hass.states.async_all(DOMAIN)
            if zone_data.component.get_entity(state.entity_id)
        ]
        # A zone made in the UI is not loaded when it is disabled, or until a
        # restart after it is enabled again.
        zones.extend(
            {
                **_format_stored_zone(
                    entity_id, zone_data.storage_collection.data[zone_id]
                ),
                "persons": [],
                "editable": True,
                "disabled": bool(
                    (entry := ent_reg.async_get(entity_id)) and entry.disabled
                ),
            }
            for entity_id, zone_id in stored.items()
            if zone_data.component.get_entity(entity_id) is None
        )
        zones.sort(key=lambda zone: (str(zone["name"]).casefold(), zone["entity_id"]))
        return ToolResult(data={"zones": list[JsonValueType](zones)})


class CreateZoneTool(Tool):
    """LLM Tool to create a zone."""

    name = "zone__create_zone"
    title = "Create zone"
    description = (
        "Create a zone, like work or school, to use in automations and to see "
        "where persons are. Returns the settings of the new zone."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(CONF_NAME): probatio.All(
                str, probatio.Strip, probatio.NonEmpty()
            ),
            probatio.Required(CONF_LATITUDE): _LATITUDE,
            probatio.Required(CONF_LONGITUDE): _LONGITUDE,
            **_ZONE_SETTINGS,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Create the zone and return its settings."""
        settings = self.parameters(tool_input.tool_args)
        item = await hass.data[DATA_ZONE].storage_collection.async_create_item(settings)
        entity_id = er.async_get(hass).async_get_entity_id(
            DOMAIN, DOMAIN, item[CONF_ID]
        )
        return ToolResult(data={"result": _format_stored_zone(entity_id, item)})


class UpdateZoneTool(Tool):
    """LLM Tool to update a zone."""

    name = "zone__update_zone"
    title = "Update zone"
    description = (
        "Update the settings of an editable zone. Only the given settings change. "
        "Returns the new settings."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required("entity_id"): cv.entity_domain(DOMAIN),
            probatio.Optional(CONF_NAME): probatio.All(
                str, probatio.Strip, probatio.NonEmpty()
            ),
            probatio.Optional(CONF_LATITUDE): _LATITUDE,
            probatio.Optional(CONF_LONGITUDE): _LONGITUDE,
            **_ZONE_SETTINGS,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Update the zone and return its settings."""
        settings = self.parameters(tool_input.tool_args)
        entity_id: str = settings.pop("entity_id")
        zone_id = _get_zone_id(hass, entity_id)
        if not settings:
            raise HomeAssistantError("Give at least one setting to change.")
        item = await hass.data[DATA_ZONE].storage_collection.async_update_item(
            zone_id, settings
        )
        return ToolResult(data={"result": _format_stored_zone(entity_id, item)})


class DeleteZoneTool(Tool):
    """LLM Tool to delete a zone."""

    name = "zone__delete_zone"
    title = "Delete zone"
    description = "Delete an editable zone."
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {probatio.Required("entity_id"): cv.entity_domain(DOMAIN)}
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Delete the zone."""
        entity_id: str = self.parameters(tool_input.tool_args)["entity_id"]
        zone_id = _get_zone_id(hass, entity_id)
        await hass.data[DATA_ZONE].storage_collection.async_delete_item(zone_id)
        return ToolResult(data={"result": {"entity_id": entity_id}})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the zone LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(
        tools=[ListZonesTool(), CreateZoneTool(), UpdateZoneTool(), DeleteZoneTool()]
    )
