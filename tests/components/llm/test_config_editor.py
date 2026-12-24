"""Tests for LLM configuration editing."""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from homeassistant.components.llm.config_editor import (
    async_create_config,
    async_delete_config,
    async_get_stored_config,
    async_update_config,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.config_editor import IdBasedConfigEditor, config_hash


@pytest.fixture
def editor(hass: HomeAssistant, tmp_path: Path) -> IdBasedConfigEditor:
    """Store items without loading their entities."""
    hass.config.config_dir = str(tmp_path)
    return IdBasedConfigEditor(
        hass, "items.yaml", str, AsyncMock(), AsyncMock(), key_order=()
    )


async def test_create_without_reload(editor: IdBasedConfigEditor) -> None:
    """Report a saved item even if no entity appears."""
    with pytest.raises(HomeAssistantError, match="Omit id"):
        await async_create_config(
            editor, "scene", "homeassistant", "new", {"id": "old"}
        )
    with patch("homeassistant.components.llm.config_editor._LOAD_TIMEOUT", 0):
        result = await async_create_config(
            editor, "scene", "homeassistant", "new", {"name": "Moon"}
        )
    assert result.data["scene_id"] == "new"
    assert "warning" in result.data
    assert await editor.async_get("new") == {"id": "new", "name": "Moon"}


async def test_other_platform(
    editor: IdBasedConfigEditor, entity_registry: er.EntityRegistry
) -> None:
    """A matching unique ID on another platform must not grant access."""
    entity_id = entity_registry.async_get_or_create("scene", "hue", "moon").entity_id
    config = {"id": "moon", "name": "Moon"}
    await editor.async_save("moon", config)
    assert await async_get_stored_config(editor, entity_id, "homeassistant") is None
    with pytest.raises(HomeAssistantError, match="not editable"):
        await async_update_config(
            editor, "homeassistant", entity_id, {}, config_hash(config)
        )
    with pytest.raises(HomeAssistantError, match="not editable"):
        await async_delete_config(editor, "homeassistant", entity_id)
    assert await editor.async_get("moon") == config


async def test_create_during_bulk_reload(
    hass: HomeAssistant,
    editor: IdBasedConfigEditor,
    entity_registry: er.EntityRegistry,
) -> None:
    """Return the assigned entity ID even when several scenes load at once."""

    async def reload_scenes(action: str, key: str) -> None:
        for unique_id in ("first", key, "last"):
            entry = entity_registry.async_get_or_create(
                "scene", "homeassistant", unique_id, suggested_object_id="moon"
            )
            hass.states.async_set(entry.entity_id, "unknown")

    editor.post_write_hook = reload_scenes
    result = await async_create_config(
        editor, "scene", "homeassistant", "new", {"name": "Moon"}
    )
    assert result.data == {"scene_id": "new", "entity_id": "scene.moon_2"}
