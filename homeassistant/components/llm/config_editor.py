"""Operations on stored configurations shared by the LLM tools."""

from typing import Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.config_editor import Config, ConfigEditor, config_hash
from homeassistant.helpers.llm import ToolResult
from homeassistant.util.json import json_loads_object


def parse_config(value: str) -> Config:
    """Decode a configuration passed as a JSON string."""
    try:
        return json_loads_object(value)
    except ValueError as err:
        raise HomeAssistantError(
            "Provide the configuration as a JSON object string."
        ) from err


def _get_key(editor: ConfigEditor[Any], entity_id: str, platform: str) -> str:
    """Return the key of the stored item behind an entity."""
    entry = er.async_get(editor.hass).async_get(entity_id)
    if entry is None or entry.platform != platform:
        raise HomeAssistantError(f"'{entity_id}' is not editable.")
    return entry.unique_id


async def async_get_stored_config(
    editor: ConfigEditor[Any], entity_id: str, platform: str
) -> ToolResult | None:
    """Return the stored config and its version, if the entity is editable."""
    try:
        config = await editor.async_get(_get_key(editor, entity_id, platform))
    except HomeAssistantError:
        # An entity stays loaded when its file can no longer be read.
        return None
    if config is None:
        return None
    return ToolResult(
        data={
            "entity_id": entity_id,
            "config": config,
            "config_version": config_hash(config),
        }
    )


async def async_update_config(
    editor: ConfigEditor[Any],
    entity_id: str,
    platform: str,
    config: Config,
    config_version: str,
) -> ToolResult:
    """Replace the version of the stored config that the caller read."""
    key = _get_key(editor, entity_id, platform)
    await editor.async_save(key, config, expected_hash=config_version)
    return ToolResult(data={"entity_id": entity_id})


async def async_delete_config(
    editor: ConfigEditor[Any], entity_id: str, platform: str, config_version: str
) -> ToolResult:
    """Delete the version of the stored config that the caller read."""
    key = _get_key(editor, entity_id, platform)
    deleted = await editor.async_delete(key, expected_hash=config_version)
    return ToolResult(data={"entity_id": entity_id, "deleted_config": deleted})
