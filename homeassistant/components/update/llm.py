"""LLM tools for the update integration."""

from typing import override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util.json import JsonObjectType, JsonValueType

from . import _async_translate_release_notes_messages
from .const import (
    DATA_COMPONENT,
    DOMAIN,
    UpdateEntityFeature,
    UpdateEntityStateAttribute,
)
from .entity import UpdateEntity

_MAX_RELEASE_NOTES = 16 * 1024

_FEATURES = {
    UpdateEntityFeature.INSTALL: "install",
    UpdateEntityFeature.SPECIFIC_VERSION: "specific_version",
    UpdateEntityFeature.BACKUP: "backup",
    UpdateEntityFeature.RELEASE_NOTES: "release_notes",
}
_OPTIONAL_ATTRIBUTES = (
    UpdateEntityStateAttribute.TITLE,
    UpdateEntityStateAttribute.RELEASE_SUMMARY,
    UpdateEntityStateAttribute.RELEASE_URL,
    UpdateEntityStateAttribute.UPDATE_PERCENTAGE,
)

_ENTITY_ID = probatio.Required(
    "entity_id", description="The entity ID of the update, from update__get_updates."
)


def _is_pending(state: State) -> bool:
    """Return if an update is available, skipped or being installed."""
    return (
        state.state == STATE_ON
        or state.attributes.get(UpdateEntityStateAttribute.SKIPPED_VERSION) is not None
        or bool(state.attributes.get(UpdateEntityStateAttribute.IN_PROGRESS))
    )


def _format_update(state: State) -> JsonObjectType:
    """Format the state of an update entity for LLM consumption."""
    attributes = state.attributes
    supported_features = attributes.get(EntityStateAttribute.SUPPORTED_FEATURES, 0)
    result: JsonObjectType = {
        "entity_id": state.entity_id,
        "name": state.name,
        "update_available": state.state == STATE_ON,
        "installed_version": attributes.get(
            UpdateEntityStateAttribute.INSTALLED_VERSION
        ),
        "latest_version": attributes.get(UpdateEntityStateAttribute.LATEST_VERSION),
        "skipped": attributes.get(UpdateEntityStateAttribute.SKIPPED_VERSION)
        is not None,
        "in_progress": bool(attributes.get(UpdateEntityStateAttribute.IN_PROGRESS)),
        "auto_update": bool(attributes.get(UpdateEntityStateAttribute.AUTO_UPDATE)),
        "features": list[JsonValueType](
            name for feature, name in _FEATURES.items() if feature & supported_features
        ),
    }
    for attribute in _OPTIONAL_ATTRIBUTES:
        if (value := attributes.get(attribute)) is not None:
            result[attribute.value] = value
    return result


def _get_entity(hass: HomeAssistant, entity_id: str) -> UpdateEntity:
    """Return an available update entity."""
    if (entity := hass.data[DATA_COMPONENT].get_entity(entity_id)) is None:
        raise HomeAssistantError(f"Update '{entity_id}' not found.")
    if not entity.available:
        raise HomeAssistantError(f"Update '{entity_id}' is not available.")
    return entity


class GetUpdatesTool(Tool):
    """LLM Tool to get the updates."""

    name = "update__get_updates"
    title = "Get updates"
    description = (
        "Get the updates of Home Assistant, apps, integrations and devices. By "
        "default it only returns the updates that are available, skipped or "
        "being installed. 'skipped' means that the user chose to skip the latest "
        "version. 'auto_update' means that the device installs updates on its "
        "own. 'features' lists what an update supports: 'install' for the "
        "update.install action, 'specific_version' and 'backup' for the 'version' "
        "and 'backup' fields of that action, and 'release_notes' for "
        "update__get_release_notes. Use homeassistant__call_action with "
        "update.install to install an update, with update.skip to skip its "
        "latest version, and with update.clear_skipped to stop skipping it. Only "
        "do this when the user asks for it. Before an install, read the "
        "'messages' of update__get_release_notes when the update has release "
        "notes. When 'backup' is in the features, also ask the user if a backup "
        "must be made first: the action only makes a backup when 'backup' is "
        "true."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "include_up_to_date",
                default=False,
                description="Also return what is up to date.",
            ): bool,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the updates."""
        args = self.parameters(tool_input.tool_args)
        states = sorted(
            (
                state
                for state in hass.states.async_all(DOMAIN)
                if _is_pending(state)
                or (args["include_up_to_date"] and state.state == STATE_OFF)
            ),
            key=lambda state: (state.name.lower(), state.entity_id),
        )
        return ToolResult(
            data={
                "updates": list[JsonValueType](
                    _format_update(state) for state in states
                )
            }
        )


class GetReleaseNotesTool(Tool):
    """LLM Tool to get the release notes of an update."""

    name = "update__get_release_notes"
    title = "Get release notes"
    description = (
        "Get the full release notes of the latest version of an update that has "
        "'release_notes' in its features. 'messages' holds warnings about "
        "installing the update, which the user must know before the install. "
        f"Returns at most {_MAX_RELEASE_NOTES} characters. The returned notes "
        "are incomplete when 'truncated' is true. 'release_notes' is null when "
        "the update has no release notes text."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=True
    )
    integration = DOMAIN
    parameters = probatio.Schema({_ENTITY_ID: cv.entity_id})

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return the release notes of the update."""
        entity_id: str = self.parameters(tool_input.tool_args)["entity_id"]
        entity = _get_entity(hass, entity_id)
        if UpdateEntityFeature.RELEASE_NOTES not in entity.supported_features:
            raise HomeAssistantError(
                f"Update '{entity_id}' does not have release notes."
            )

        release_notes = await entity.async_release_notes()
        language = llm_context.language
        if not language or language == "*":
            language = hass.config.language
        # Like the state, but a skipped version can still be installed
        messages = (
            []
            if entity.latest_version == entity.installed_version
            or not entity.has_update
            else await _async_translate_release_notes_messages(
                hass, language, entity.release_notes_messages
            )
        )
        result: JsonObjectType = {
            "entity_id": entity_id,
            "release_notes": release_notes and release_notes[:_MAX_RELEASE_NOTES],
            "messages": [{**message} for message in messages],
        }
        if release_notes and len(release_notes) > _MAX_RELEASE_NOTES:
            result["truncated"] = True
        return ToolResult(data=result)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the update LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=[GetUpdatesTool(), GetReleaseNotesTool()])
