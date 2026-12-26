"""Tests for the LLM operations on stored configurations."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from homeassistant.components.llm.config_editor import (
    async_delete_config,
    async_get_stored_config,
    async_update_config,
    parse_config,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.config_editor import KeyBasedConfigEditor


@pytest.fixture
async def editor(hass: HomeAssistant, tmp_path: Path) -> KeyBasedConfigEditor:
    """Return an editor with one stored item."""
    hass.config.config_dir = str(tmp_path)
    editor = KeyBasedConfigEditor(hass, "items.yaml", str, AsyncMock(), AsyncMock())
    await editor.async_save("moon", {"name": "Moon"})
    return editor


@pytest.mark.parametrize("value", ["[]", "{", "text"])
def test_parse_invalid_config(value: str) -> None:
    """Only accept a JSON object."""
    with pytest.raises(HomeAssistantError, match="JSON object"):
        parse_config(value)


async def test_edit_renamed_entity(
    editor: KeyBasedConfigEditor, entity_registry: er.EntityRegistry
) -> None:
    """Find the stored item by unique ID, not by entity ID."""
    entity_id = entity_registry.async_get_or_create(
        "script", "script", "moon", suggested_object_id="evening"
    ).entity_id
    stored = await async_get_stored_config(editor, entity_id, "script")
    assert stored is not None
    assert stored.data["config"] == {"name": "Moon"}

    updated = await async_update_config(
        editor, entity_id, "script", {"name": "Sun"}, stored.data["config_version"]
    )
    assert updated.data == {"entity_id": entity_id}
    assert await editor.async_get("moon") == {"name": "Sun"}

    stored = await async_get_stored_config(editor, entity_id, "script")
    assert stored is not None
    deleted = await async_delete_config(
        editor, entity_id, "script", stored.data["config_version"]
    )
    assert deleted.data == {"entity_id": entity_id, "deleted_config": {"name": "Sun"}}
    assert await editor.async_get("moon") is None


@pytest.mark.parametrize(
    ("platform", "unique_id"), [("other", "moon"), ("script", "not_stored")]
)
async def test_not_editable(
    editor: KeyBasedConfigEditor,
    entity_registry: er.EntityRegistry,
    platform: str,
    unique_id: str,
) -> None:
    """Reject entities that are not stored in the file."""
    entity_id = entity_registry.async_get_or_create(
        "script", platform, unique_id
    ).entity_id
    assert await async_get_stored_config(editor, entity_id, "script") is None
    with pytest.raises(HomeAssistantError):
        await async_update_config(editor, entity_id, "script", {}, "version")
    with pytest.raises(HomeAssistantError):
        await async_delete_config(editor, entity_id, "script", "version")
    assert await editor.async_get("moon") == {"name": "Moon"}


async def test_unreadable_file(
    editor: KeyBasedConfigEditor, entity_registry: er.EntityRegistry, tmp_path: Path
) -> None:
    """Let the caller fall back to the loaded config."""
    entity_id = entity_registry.async_get_or_create(
        "script", "script", "moon"
    ).entity_id
    (tmp_path / "items.yaml").write_text("moon: [")
    assert await async_get_stored_config(editor, entity_id, "script") is None
