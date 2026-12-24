"""Shared operations for LLM tools that edit stored entity configurations."""

import asyncio
from pathlib import Path
from typing import Any

import probatio
import yaml

from homeassistant.config import SCENE_CONFIG_PATH, YAML_CONFIG_FILE
from homeassistant.const import CONF_ID, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.config_editor import (
    Config,
    ConfigEditor,
    ConfigReloadError,
    IdBasedConfigEditor,
    config_hash,
)
from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.llm import ToolResult
from homeassistant.helpers.validation_errors import (
    ValidationErrorInfo,
    ValidationErrors,
    humanize_validation_errors,
    iter_validation_errors,
)
from homeassistant.util.json import json_loads_object


def parse_config(value: str) -> Config:
    """Decode the JSON object before integration validation."""
    try:
        return json_loads_object(value)
    except ValueError as err:
        raise HomeAssistantError(
            "Provide the configuration as a JSON object string."
        ) from err


def _check_source(config_path: str, domain: str, filename: str) -> None:
    """Check the include itself, even if the included file is empty."""
    try:
        with open(config_path, encoding="utf-8") as file:
            root = yaml.compose(file, Loader=yaml.SafeLoader)
    except (OSError, yaml.YAMLError) as err:
        raise HomeAssistantError("Cannot read configuration.yaml.") from err
    if isinstance(root, yaml.MappingNode):
        for key, value in root.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            try:
                section_domain = cv.domain_key(key.value)
            except probatio.Invalid:
                continue
            if (
                section_domain == domain
                and isinstance(value, yaml.ScalarNode)
                and value.tag == "!include"
                and Path(value.value) == Path(filename)
            ):
                return
    raise HomeAssistantError(
        f"Editing requires '{domain}: !include {filename}' in configuration.yaml."
    )


async def _async_check_source(editor: ConfigEditor[Any], domain: str) -> None:
    await editor.hass.async_add_executor_job(
        _check_source, editor.hass.config.path(YAML_CONFIG_FILE), domain, editor.path
    )


async def async_get_stored_config(
    editor: ConfigEditor[Any], entity_id: str, platform: str
) -> ToolResult | None:
    """Return the stored config and its revision, if the UI can edit it."""
    entry = er.async_get(editor.hass).async_get(entity_id)
    if entry is None or entry.platform != platform:
        return None
    try:
        await _async_check_source(editor, entry.domain)
        if not isinstance(
            config := await editor.async_get(entry.unique_id, for_edit=True), dict
        ):
            return None
        version = config_hash(config)
    except HomeAssistantError:
        # A loaded entity can outlive a broken or unsupported YAML file.
        return None
    return ToolResult(
        data={
            "entity_id": entity_id,
            "config": json_loads_object(json_dumps(config)),
            "config_version": version,
        }
    )


async def _async_save_config(
    editor: ConfigEditor[Any], key: str, config: Config, *, expected_hash: str | None
) -> None:
    """Report validation errors with paths into the submitted config."""
    try:
        # Closing a conversation must not interrupt a write or its reload.
        await asyncio.shield(
            editor.hass.async_create_task(
                editor.async_save(key, config, expected_hash=expected_hash)
            )
        )
    except (probatio.Invalid, ValidationErrors) as err:
        # The scene platform validates a list containing the submitted scene.
        if editor.path == SCENE_CONFIG_PATH:
            err = ValidationErrors(
                ValidationErrorInfo(error.exception, error.path[2:])
                if error.path[:2] == ("states", 0)
                else error
                for error in iter_validation_errors(err)
            )
        raise HomeAssistantError(humanize_validation_errors(config, err)) from err


async def async_create_config(
    editor: ConfigEditor[Any], domain: str, platform: str, key: str, config: Config
) -> ToolResult:
    """Create an item and return its entity ID after reload."""
    hass = editor.hass
    registry = er.async_get(hass)
    if isinstance(editor, IdBasedConfigEditor) and CONF_ID in config:
        raise HomeAssistantError("Omit id when creating a new configuration.")
    await _async_check_source(editor, domain)
    try:
        await _async_save_config(editor, key, config, expected_hash=None)
    except ConfigReloadError as err:
        return ToolResult(data={f"{domain}_id": key, "warning": str(err)})

    entity_id = registry.async_get_entity_id(domain, platform, key)
    if entity_id is None or (
        hass.states.get(entity_id) is None and not _is_disabled(registry, entity_id)
    ):
        return ToolResult(
            data={
                f"{domain}_id": key,
                "warning": (
                    f"Saved to {editor.path}, but the {domain} has not loaded. "
                    "Check the logs before retrying."
                ),
            }
        )
    result = _save_result(editor, entity_id)
    result.data[f"{domain}_id"] = key
    return result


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
    await _async_check_source(editor, entry.domain)
    try:
        await _async_save_config(
            editor, entry.unique_id, config, expected_hash=expected_hash
        )
    except ConfigReloadError as err:
        return ToolResult(data={"entity_id": entity_id, "warning": str(err)})
    return _save_result(editor, entity_id)


def _is_disabled(registry: er.EntityRegistry, entity_id: str) -> bool:
    """Disabled entities have no state after a successful reload."""
    entry = registry.async_get(entity_id)
    return entry is not None and entry.disabled


def _save_result(editor: ConfigEditor[Any], entity_id: str) -> ToolResult:
    """Report when a saved entity is missing or unavailable after reload."""
    result = ToolResult(data={"entity_id": entity_id})
    if (state := editor.hass.states.get(entity_id)) is None:
        if _is_disabled(er.async_get(editor.hass), entity_id):
            return result
        result.data["warning"] = (
            f"Saved to {editor.path}, but {entity_id} has not loaded."
        )
    elif state.state == STATE_UNAVAILABLE:
        result.data["warning"] = (
            f"Saved to {editor.path}, but {entity_id} is unavailable."
        )
    return result


async def async_delete_config(
    editor: ConfigEditor[Any], platform: str, entity_id: str, expected_hash: str
) -> ToolResult:
    """Delete a stored configuration and return it for recovery."""
    entry = er.async_get(editor.hass).async_get(entity_id)
    if entry is None or entry.platform != platform:
        raise HomeAssistantError(f"'{entity_id}' is not editable.")
    await _async_check_source(editor, entry.domain)
    deleted = await asyncio.shield(
        editor.hass.async_create_task(
            editor.async_delete(entry.unique_id, expected_hash=expected_hash)
        )
    )
    if deleted is None:
        raise HomeAssistantError(f"'{entity_id}' is not editable.")
    return ToolResult(
        data={
            "entity_id": entity_id,
            f"{entry.domain}_id": entry.unique_id,
            "deleted_config": json_loads_object(json_dumps(deleted)),
        }
    )
