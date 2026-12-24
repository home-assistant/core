"""Shared operations for LLM tools that edit stored entity configurations."""

import asyncio
from typing import Any

import probatio

from homeassistant.const import CONF_ID
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.config_editor import (
    Config,
    ConfigEditor,
    IdBasedConfigEditor,
    config_hash,
)
from homeassistant.helpers.event import async_track_state_added_domain
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.llm import ToolResult
from homeassistant.helpers.validation_errors import (
    ValidationErrors,
    humanize_validation_errors,
)
from homeassistant.util.json import json_loads_object

_LOAD_TIMEOUT = 5


async def async_get_stored_config(
    editor: ConfigEditor[Any], entity_id: str, platform: str
) -> ToolResult | None:
    """Return the stored config and its revision, if the UI can edit it."""
    entry = er.async_get(editor.hass).async_get(entity_id)
    if entry is None or entry.platform != platform:
        return None
    if (config := await editor.async_get(entry.unique_id)) is None:
        return None
    return ToolResult(
        data={
            "entity_id": entity_id,
            "config": json_loads_object(json_dumps(config)),
            "config_version": config_hash(config),
        }
    )


async def _async_save_config(
    editor: ConfigEditor[Any], key: str, config: Config, *, expected_hash: str | None
) -> None:
    """Report validation errors with paths into the submitted config."""
    try:
        await editor.async_save(key, config, expected_hash=expected_hash)
    except (probatio.Invalid, ValidationErrors) as err:
        raise HomeAssistantError(humanize_validation_errors(config, err)) from err


async def async_create_config(
    editor: ConfigEditor[Any], domain: str, platform: str, key: str, config: Config
) -> ToolResult:
    """Create an item and return its entity ID after the scheduled reload."""
    hass = editor.hass
    registry = er.async_get(hass)
    if isinstance(editor, IdBasedConfigEditor) and CONF_ID in config:
        raise HomeAssistantError("Omit id when creating a new configuration.")
    await _async_save_config(editor, key, config, expected_hash=None)

    # Reload runs in the background and can choose a different entity ID
    # when the suggested one is already in use.
    loaded: asyncio.Future[str] = hass.loop.create_future()

    @callback
    def state_added(_: object) -> None:
        if loaded.done():
            return
        if (
            entity_id := registry.async_get_entity_id(domain, platform, key)
        ) and hass.states.get(entity_id):
            loaded.set_result(entity_id)

    unsub = async_track_state_added_domain(hass, domain, state_added)
    try:
        state_added(None)
        async with asyncio.timeout(_LOAD_TIMEOUT):
            entity_id = await loaded
    except TimeoutError:
        return ToolResult(
            data={
                f"{domain}_id": key,
                "warning": (
                    f"Saved to {editor.path}, but the {domain} has not loaded yet. "
                    "Check the logs before retrying."
                ),
            }
        )
    finally:
        unsub()
    return ToolResult(data={f"{domain}_id": key, "entity_id": entity_id})


async def async_update_config(
    editor: ConfigEditor[Any],
    platform: str,
    entity_id: str,
    config: Config,
    expected_hash: str,
) -> ToolResult:
    """Replace the stored item identified by the entity registry."""
    entry = er.async_get(editor.hass).async_get(entity_id)
    if entry is None or entry.platform != platform:
        raise HomeAssistantError(f"'{entity_id}' is not editable.")
    if (
        isinstance(editor, IdBasedConfigEditor)
        and config.get(CONF_ID, entry.unique_id) != entry.unique_id
    ):
        raise HomeAssistantError("Cannot change the configuration ID.")
    await _async_save_config(
        editor, entry.unique_id, config, expected_hash=expected_hash
    )
    return ToolResult(data={"entity_id": entity_id})


async def async_delete_config(
    editor: ConfigEditor[Any], platform: str, entity_id: str
) -> ToolResult:
    """Delete a stored configuration and return it for recovery."""
    if (
        (entry := er.async_get(editor.hass).async_get(entity_id)) is None
        or entry.platform != platform
        or (deleted := await editor.async_delete(entry.unique_id)) is None
    ):
        raise HomeAssistantError(f"'{entity_id}' is not editable.")
    return ToolResult(
        data={
            "entity_id": entity_id,
            "deleted_config": json_loads_object(json_dumps(deleted)),
        }
    )
