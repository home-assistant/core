"""LLM tools for the person integration."""

from typing import Any, override

import probatio

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.components.llm import LLMTools
from homeassistant.const import CONF_ID, CONF_NAME
from homeassistant.core import HomeAssistant, callback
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

from .const import CONF_DEVICE_TRACKERS, CONF_USER_ID, DATA_PERSON, DOMAIN

_NON_EMPTY_STRING = probatio.All(str, probatio.Strip, probatio.NonEmpty())
_PERSON_SETTINGS = {
    probatio.Optional(
        CONF_USER_ID,
        description=(
            "The ID of the Home Assistant user that this person logs in with. A "
            "user can only belong to one person. An empty string means no user."
        ),
    ): probatio.All(str, probatio.Strip),
    probatio.Optional(
        CONF_DEVICE_TRACKERS,
        description=(
            "The device tracker entities that give the location of the person. "
            "This list replaces the current list."
        ),
    ): [cv.entity_domain(DEVICE_TRACKER_DOMAIN)],
}
_ENTITY_ID = probatio.Required(
    "entity_id", description="The entity ID of the person, from person__list_persons."
)


def _get_person_id(hass: HomeAssistant, entity_id: str) -> str:
    """Return the person ID of a person made in the UI."""
    ent_reg = er.async_get(hass)
    data = hass.data[DATA_PERSON]
    for person_id in data.storage_collection.data:
        if ent_reg.async_get_entity_id(DOMAIN, DOMAIN, person_id) == entity_id:
            return person_id
    for person in data.yaml_collection.async_items():
        if ent_reg.async_get_entity_id(DOMAIN, DOMAIN, person[CONF_ID]) == entity_id:
            raise HomeAssistantError(
                f"Person '{entity_id}' comes from configuration.yaml and cannot be "
                "changed."
            )
    raise HomeAssistantError(f"Person '{entity_id}' not found.")


def _format_person(
    hass: HomeAssistant, item: dict[str, Any], editable: bool
) -> JsonObjectType:
    """Format a person for LLM consumption."""
    entity_id = er.async_get(hass).async_get_entity_id(DOMAIN, DOMAIN, item[CONF_ID])
    person: JsonObjectType = {
        "entity_id": entity_id,
        "name": item[CONF_NAME],
        "user_id": item.get(CONF_USER_ID),
        "device_trackers": list[JsonValueType](item[CONF_DEVICE_TRACKERS]),
        "editable": editable,
    }
    if entity_id and (state := hass.states.get(entity_id)):
        person["state"] = state.state
    return person


class ListPersonsTool(Tool):
    """LLM Tool to list the persons."""

    name = "person__list_persons"
    title = "List persons"
    description = (
        "List the persons, sorted by name, with their user and the device "
        "trackers that give their location. 'state' is where the person is: "
        "'home', 'not_home' or the name of a zone. Only editable persons can be "
        "changed with the person tools. Persons that are not editable come from "
        "configuration.yaml."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the persons."""
        data = hass.data[DATA_PERSON]
        persons = [
            _format_person(hass, item, editable)
            for items, editable in (
                (data.storage_collection.async_items(), True),
                (data.yaml_collection.async_items(), False),
            )
            for item in items
        ]
        persons.sort(key=lambda person: str(person["name"]).casefold())
        return ToolResult(data={"persons": list[JsonValueType](persons)})


class CreatePersonTool(Tool):
    """LLM Tool to create a person."""

    name = "person__create_person"
    title = "Create person"
    description = (
        "Create a person, to follow where someone is with device trackers. "
        "Returns the new person."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=False, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {probatio.Required(CONF_NAME): _NON_EMPTY_STRING, **_PERSON_SETTINGS}
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Create the person and return it."""
        settings = self.parameters(tool_input.tool_args)
        # The person integration expects that each stored person has a user ID
        settings[CONF_USER_ID] = settings.get(CONF_USER_ID) or None
        try:
            item = await hass.data[DATA_PERSON].storage_collection.async_create_item(
                settings
            )
        except ValueError as err:
            raise HomeAssistantError(f"Cannot create the person: {err}") from err
        return ToolResult(data={"result": _format_person(hass, item, True)})


class UpdatePersonTool(Tool):
    """LLM Tool to update a person."""

    name = "person__update_person"
    title = "Update person"
    description = (
        "Update the settings of an editable person. Only the given settings "
        "change. Returns the updated person."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            _ENTITY_ID: cv.entity_domain(DOMAIN),
            probatio.Optional(CONF_NAME): _NON_EMPTY_STRING,
            **_PERSON_SETTINGS,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Update the person and return it."""
        settings = self.parameters(tool_input.tool_args)
        person_id = _get_person_id(hass, settings.pop("entity_id"))
        if not settings:
            raise HomeAssistantError("Give at least one setting to change.")
        if CONF_USER_ID in settings:
            settings[CONF_USER_ID] = settings[CONF_USER_ID] or None
        storage_collection = hass.data[DATA_PERSON].storage_collection
        # The storage collection clears the device trackers when they are not given
        settings.setdefault(
            CONF_DEVICE_TRACKERS,
            storage_collection.data[person_id][CONF_DEVICE_TRACKERS],
        )
        try:
            item = await storage_collection.async_update_item(person_id, settings)
        except ValueError as err:
            raise HomeAssistantError(f"Cannot update the person: {err}") from err
        return ToolResult(data={"result": _format_person(hass, item, True)})


class DeletePersonTool(Tool):
    """LLM Tool to delete a person."""

    name = "person__delete_person"
    title = "Delete person"
    description = (
        "Delete an editable person. This does not delete the user account of "
        "the person: the account stays and can still log in. The device trackers "
        "also stay. Only delete a person when the user asks for it."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema({_ENTITY_ID: cv.entity_domain(DOMAIN)})

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Delete the person."""
        entity_id: str = self.parameters(tool_input.tool_args)["entity_id"]
        person_id = _get_person_id(hass, entity_id)
        await hass.data[DATA_PERSON].storage_collection.async_delete_item(person_id)
        return ToolResult(data={"result": {"entity_id": entity_id}})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the person LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(
        tools=[
            ListPersonsTool(),
            CreatePersonTool(),
            UpdatePersonTool(),
            DeletePersonTool(),
        ]
    )
