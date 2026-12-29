"""LLM tools for the update integration."""

import asyncio
import logging
from typing import Any, override

import probatio

from homeassistant.components.llm import LLMTools
from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute, TargetKey
from homeassistant.core import HomeAssistant, ServiceResponse, State, callback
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
    UpdateService,
    UpdateServiceArgument,
)
from .entity import UpdateEntity

_LOGGER = logging.getLogger(__name__)

_INSTALL_WAIT = 10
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
        "own. 'features' lists what an update supports: 'install' for "
        "update__install, 'specific_version' and 'backup' for its options, and "
        "'release_notes' for update__get_release_notes."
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
        "are incomplete when 'truncated' is true."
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

        release_notes = await entity.async_release_notes() or ""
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
            "release_notes": release_notes[:_MAX_RELEASE_NOTES],
            "messages": [{**message} for message in messages],
        }
        if len(release_notes) > _MAX_RELEASE_NOTES:
            result["truncated"] = True
        return ToolResult(data=result)


class InstallTool(Tool):
    """LLM Tool to install an update."""

    name = "update__install"
    title = "Install update"
    description = (
        "Install an update that has 'install' in its features. An install can "
        "restart Home Assistant or the device, and it cannot be undone, so only "
        "install an update when the user asks for it. Read the 'messages' of "
        "update__get_release_notes first, when the update has release notes. "
        "Status 'finished' comes with the version that is now installed. With "
        "status 'in_progress', the install takes longer and continues, or the "
        "device installs the update later: use update__get_updates to follow it."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=False, open_world=True
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            _ENTITY_ID: cv.entity_id,
            probatio.Optional(
                "version",
                description=(
                    "The version to install (default: the latest version). Only "
                    "for an update with 'specific_version' in its features."
                ),
            ): probatio.All(str, probatio.Strip, probatio.NonEmpty()),
            probatio.Optional(
                "backup",
                default=False,
                description=(
                    "Create a backup before the install. Only for an update with "
                    "'backup' in its features."
                ),
            ): bool,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Install the update."""
        args = self.parameters(tool_input.tool_args)
        entity_id: str = args["entity_id"]
        entity = _get_entity(hass, entity_id)
        # The latest version can change during the install
        version = args.get("version", entity.latest_version)
        service_data: dict[str, Any] = {UpdateServiceArgument.BACKUP: args["backup"]}
        if "version" in args:
            service_data[UpdateServiceArgument.VERSION] = args["version"]

        install = hass.async_create_task(
            hass.services.async_call(
                DOMAIN,
                UpdateService.INSTALL,
                service_data,
                blocking=True,
                context=llm_context.context,
                target={TargetKey.ENTITY_ID: entity_id},
            )
        )
        # An install can take long, and it can restart Home Assistant
        done, _ = await asyncio.wait([install], timeout=_INSTALL_WAIT)
        if done:
            install.result()
            # Some devices only take the command and install the update later
            if entity.installed_version == version:
                return ToolResult(
                    data={
                        "entity_id": entity_id,
                        "status": "finished",
                        "installed_version": entity.installed_version,
                    }
                )
        else:

            @callback
            def log_install_error(install: asyncio.Task[ServiceResponse]) -> None:
                """Log an error that comes after the tool returned."""
                if not install.cancelled() and (err := install.exception()):
                    _LOGGER.error("Error installing %s: %s", entity_id, err)

            install.add_done_callback(log_install_error)

        return ToolResult(data={"entity_id": entity_id, "status": "in_progress"})


class SkipTool(Tool):
    """LLM Tool to skip an update or to stop skipping it."""

    name = "update__skip"
    title = "Skip update"
    description = (
        "Skip the latest version of an update, or stop skipping it. Home "
        "Assistant no longer shows a skipped version as an available update. A "
        "newer version shows again. Only skip an update when the user asks for "
        "it. An update with auto_update cannot be skipped."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            _ENTITY_ID: cv.entity_id,
            probatio.Required(
                "skip",
                description=(
                    "True to skip the latest version, false to stop skipping it."
                ),
            ): bool,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Skip the update, or stop skipping it."""
        args = self.parameters(tool_input.tool_args)
        entity_id: str = args["entity_id"]
        _get_entity(hass, entity_id)
        await hass.services.async_call(
            DOMAIN,
            UpdateService.SKIP if args["skip"] else UpdateService.CLEAR_SKIPPED,
            blocking=True,
            context=llm_context.context,
            target={TargetKey.ENTITY_ID: entity_id},
        )
        return ToolResult(data={"entity_id": entity_id, "skipped": args["skip"]})


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return the update LLM tools for the Home Assistant API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(
        tools=[GetUpdatesTool(), GetReleaseNotesTool(), InstallTool(), SkipTool()]
    )
