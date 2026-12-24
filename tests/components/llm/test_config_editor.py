"""Tests for LLM configuration editing."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import probatio
import pytest

from homeassistant.components.llm.config_editor import (
    async_create_config,
    async_delete_config,
    async_get_stored_config,
    async_update_config,
    parse_config,
)
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.config_editor import (
    IdBasedConfigEditor,
    KeyBasedConfigEditor,
    config_hash,
)


@pytest.fixture
def editor(hass: HomeAssistant, tmp_path: Path) -> IdBasedConfigEditor:
    """Store items without loading their entities."""
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "configuration.yaml").write_text("scene: !include items.yaml\n")
    return IdBasedConfigEditor(
        hass, "items.yaml", str, AsyncMock(), AsyncMock(), key_order=()
    )


async def test_create_without_reload(editor: IdBasedConfigEditor) -> None:
    """Report a saved item even if no entity appears."""
    with pytest.raises(HomeAssistantError, match="Omit id"):
        await async_create_config(
            editor, "scene", "homeassistant", "new", {"id": "old"}
        )
    result = await async_create_config(
        editor, "scene", "homeassistant", "new", {"name": "Moon"}
    )
    assert result.data["scene_id"] == "new"
    assert "warning" in result.data
    assert await editor.async_get("new") == {"id": "new", "name": "Moon"}


@pytest.mark.parametrize(
    ("disabled_by", "expected_create", "expected_update"),
    [
        pytest.param(
            None,
            {
                "scene_id": "moon",
                "warning": (
                    "Saved to items.yaml, but the scene has not loaded. "
                    "Check the logs before retrying."
                ),
            },
            {
                "entity_id": "scene.moon",
                "warning": "Saved to items.yaml, but scene.moon has not loaded.",
            },
            id="enabled",
        ),
        pytest.param(
            er.RegistryEntryDisabler.USER,
            {"scene_id": "moon", "entity_id": "scene.moon"},
            {"entity_id": "scene.moon"},
            id="disabled",
        ),
    ],
)
async def test_save_without_state(
    editor: IdBasedConfigEditor,
    entity_registry: er.EntityRegistry,
    disabled_by: er.RegistryEntryDisabler | None,
    expected_create: dict[str, str],
    expected_update: dict[str, str],
) -> None:
    """Only disabled entities are expected to have no state after a save."""
    entry = entity_registry.async_get_or_create(
        "scene",
        "homeassistant",
        "moon",
        suggested_object_id="moon",
        disabled_by=disabled_by,
    )
    created = await async_create_config(
        editor, "scene", "homeassistant", "moon", {"name": "Moon"}
    )
    updated = await async_update_config(
        editor,
        "homeassistant",
        entry.entity_id,
        {"name": "Sun"},
        config_hash("moon", {"id": "moon", "name": "Moon"}),
    )
    assert created.data == expected_create
    assert updated.data == expected_update


async def test_reassigned_script_entity_id(
    hass: HomeAssistant, tmp_path: Path, entity_registry: er.EntityRegistry
) -> None:
    """A version cannot authorize edits to an identical script under another key."""
    hass.config.config_dir = str(tmp_path)
    (tmp_path / "configuration.yaml").write_text("script: !include scripts.yaml\n")
    editor = KeyBasedConfigEditor(hass, "scripts.yaml", str, AsyncMock(), AsyncMock())
    config = {"sequence": []}
    await editor.async_save("first", config)
    await editor.async_save("second", config)
    first = entity_registry.async_get_or_create("script", "script", "first")
    second = entity_registry.async_get_or_create("script", "script", "second")
    entity_id = first.entity_id
    stored = await async_get_stored_config(editor, entity_id, "script")
    assert stored is not None
    version = stored.data["config_version"]

    entity_registry.async_update_entity(entity_id, new_entity_id="script.renamed")
    entity_registry.async_update_entity(second.entity_id, new_entity_id=entity_id)

    with pytest.raises(HomeAssistantError, match="changed"):
        await async_update_config(
            editor, "script", entity_id, {"alias": "Updated"}, version
        )
    with pytest.raises(HomeAssistantError, match="changed"):
        await async_delete_config(editor, "script", entity_id, version)
    assert await editor.async_get("second") == config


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
            editor, "homeassistant", entity_id, {}, config_hash("moon", config)
        )
    with pytest.raises(HomeAssistantError, match="not editable"):
        await async_delete_config(
            editor, "homeassistant", entity_id, config_hash("moon", config)
        )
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


@pytest.mark.parametrize("value", ["not json", "[]", "null"])
def test_invalid_config(value: str) -> None:
    """Require a JSON object."""
    with pytest.raises(HomeAssistantError, match="JSON object"):
        parse_config(value)


@pytest.mark.parametrize("include_id", [False, True])
async def test_update_by_id(
    editor: IdBasedConfigEditor, entity_registry: er.EntityRegistry, include_id: bool
) -> None:
    """The stored ID cannot be changed or dropped on update."""
    entity_id = entity_registry.async_get_or_create(
        "scene", "homeassistant", "moon"
    ).entity_id
    original = {"id": "moon", "name": "Moon"}
    await editor.async_save("moon", original)
    version = config_hash("moon", original)
    with pytest.raises(HomeAssistantError, match="Cannot change"):
        await async_update_config(
            editor, "homeassistant", entity_id, {"id": "sun"}, version
        )
    assert await editor.async_get("moon") == original
    updated = {"name": "New moon"}
    if include_id:
        updated["id"] = "moon"
    result = await async_update_config(
        editor, "homeassistant", entity_id, updated, version
    )
    assert result.data["entity_id"] == entity_id
    assert "has not loaded" in result.data["warning"]
    assert await editor.async_get("moon") == {"id": "moon", "name": "New moon"}


@pytest.mark.parametrize(
    "source", ["scene: !include custom.yaml", '"scene ": !include items.yaml']
)
async def test_unused_file(
    editor: IdBasedConfigEditor,
    entity_registry: er.EntityRegistry,
    tmp_path: Path,
    source: str,
) -> None:
    """A matching ID in a stale file does not make it editable."""
    entity_id = entity_registry.async_get_or_create(
        "scene", "homeassistant", "moon"
    ).entity_id
    original = {"id": "moon", "name": "Moon"}
    await editor.async_save("moon", original)
    (tmp_path / "configuration.yaml").write_text(source)
    assert await async_get_stored_config(editor, entity_id, "homeassistant") is None
    with pytest.raises(HomeAssistantError, match="!include items.yaml"):
        await async_create_config(editor, "scene", "homeassistant", "sun", {})
    with pytest.raises(HomeAssistantError, match="!include items.yaml"):
        await async_update_config(
            editor, "homeassistant", entity_id, {}, config_hash("moon", original)
        )
    with pytest.raises(HomeAssistantError, match="!include items.yaml"):
        await async_delete_config(
            editor, "homeassistant", entity_id, config_hash("moon", original)
        )
    assert await editor.async_get("moon") == original
    assert await editor.async_get("sun") is None


@pytest.mark.parametrize(
    "yaml",
    [
        "- id: [",
        "id: moon",
        "- null",
        "123",
        "- id: moon\n  name: !secret name",
        "- id: moon\n  variables: {1: one}",
    ],
)
async def test_read_only_yaml(
    editor: IdBasedConfigEditor,
    entity_registry: er.EntityRegistry,
    tmp_path: Path,
    yaml: str,
) -> None:
    """Unreadable or lossy YAML must leave the live config available."""
    entity_id = entity_registry.async_get_or_create(
        "scene", "homeassistant", "moon"
    ).entity_id
    (tmp_path / "items.yaml").write_text(yaml)
    assert await async_get_stored_config(editor, entity_id, "homeassistant") is None


async def test_duplicate_id_after_read(
    editor: IdBasedConfigEditor, entity_registry: er.EntityRegistry, tmp_path: Path
) -> None:
    """A version for one item cannot cover a second item with the same ID."""
    entity_id = entity_registry.async_get_or_create(
        "scene", "homeassistant", "moon"
    ).entity_id
    path = tmp_path / "items.yaml"
    original = "- id: moon\n  name: Moon\n"
    path.write_text(original)
    stored = await async_get_stored_config(editor, entity_id, "homeassistant")
    assert stored is not None
    version = stored.data["config_version"]

    contents = original + "- id: moon\n  name: Other moon\n"
    path.write_text(contents)
    with pytest.raises(HomeAssistantError, match="Duplicate"):
        await async_update_config(
            editor, "homeassistant", entity_id, {"name": "Sun"}, version
        )
    with pytest.raises(HomeAssistantError, match="Duplicate"):
        await async_delete_config(editor, "homeassistant", entity_id, version)
    assert path.read_text() == contents
    assert await async_get_stored_config(editor, entity_id, "homeassistant") is None
    assert await editor.async_get("moon") == {"id": "moon", "name": "Moon"}


async def test_invalid_item_after_match(
    editor: IdBasedConfigEditor, entity_registry: er.EntityRegistry, tmp_path: Path
) -> None:
    """Only offer a version if the entire list can be edited."""
    entity_id = entity_registry.async_get_or_create(
        "scene", "homeassistant", "moon"
    ).entity_id
    path = tmp_path / "items.yaml"
    original = {"id": "moon", "name": "Moon"}
    contents = "- id: moon\n  name: Moon\n- null\n"
    path.write_text(contents)
    assert await editor.async_get("moon") == original
    assert await async_get_stored_config(editor, entity_id, "homeassistant") is None
    with pytest.raises(HomeAssistantError, match="mapping"):
        await async_update_config(
            editor,
            "homeassistant",
            entity_id,
            {"name": "Sun"},
            config_hash("moon", original),
        )
    assert path.read_text() == contents


async def test_scene_error_path(editor: IdBasedConfigEditor, tmp_path: Path) -> None:
    """Point to the submitted scene field without the platform wrapper."""
    editor.path = "scenes.yaml"
    (tmp_path / "configuration.yaml").write_text("scene: !include scenes.yaml\n")
    editor.async_validate = AsyncMock(
        side_effect=probatio.Invalid("invalid icon", path=["states", 0, "icon"])
    )
    with pytest.raises(HomeAssistantError, match="wrong_icon") as exc:
        await async_create_config(
            editor, "scene", "homeassistant", "new", {"icon": "wrong_icon"}
        )
    assert "states[0]" not in str(exc.value)


@pytest.mark.parametrize(
    "error", [HomeAssistantError("Cannot reload"), FileNotFoundError("Cannot reload")]
)
async def test_failed_reload(
    editor: IdBasedConfigEditor,
    entity_registry: er.EntityRegistry,
    error: Exception,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed reload must not prompt another creation."""
    editor.post_write_hook = AsyncMock(side_effect=error)
    result = await async_create_config(
        editor, "scene", "homeassistant", "moon", {"name": "Moon"}
    )
    assert result.data["scene_id"] == "moon"
    assert "reload failed" in result.data["warning"]
    assert "Cannot reload" in caplog.text
    stored = {"id": "moon", "name": "Moon"}
    assert await editor.async_get("moon") == stored
    entity_id = entity_registry.async_get_or_create(
        "scene", "homeassistant", "moon"
    ).entity_id
    result = await async_update_config(
        editor, "homeassistant", entity_id, {"name": "Sun"}, config_hash("moon", stored)
    )
    assert "reload failed" in result.data["warning"]
    assert await editor.async_get("moon") == {"id": "moon", "name": "Sun"}


@pytest.mark.parametrize("contents", ["false", "0", "{}", "''"])
async def test_create_invalid_root(
    editor: IdBasedConfigEditor, tmp_path: Path, contents: str
) -> None:
    """A falsy YAML value of the wrong type is not an empty file."""
    path = tmp_path / "items.yaml"
    path.write_text(contents)
    with pytest.raises(HomeAssistantError, match="Expected a list"):
        await async_create_config(editor, "scene", "homeassistant", "moon", {})
    assert path.read_text() == contents


async def test_cancel_queued_edits(
    editor: IdBasedConfigEditor, entity_registry: er.EntityRegistry
) -> None:
    """Closing the conversation cancels edits waiting for an earlier reload."""
    entry = entity_registry.async_get_or_create("scene", "homeassistant", "moon")
    started = asyncio.Event()
    finish = asyncio.Event()

    async def reload(action: str, key: str) -> None:
        started.set()
        await finish.wait()

    editor.post_write_hook = reload
    first = editor.hass.async_create_task(
        editor.async_save("moon", {}, expected_hash=None)
    )
    await started.wait()
    try:
        # Let both tools reach the editor lock without waiting for file I/O.
        with patch("homeassistant.components.llm.config_editor._async_check_source"):
            create = editor.hass.async_create_task(
                async_create_config(editor, "scene", "homeassistant", "sun", {}),
                eager_start=True,
            )
            delete = editor.hass.async_create_task(
                async_delete_config(
                    editor,
                    "homeassistant",
                    entry.entity_id,
                    config_hash("moon", {"id": "moon"}),
                ),
                eager_start=True,
            )
            for task in (create, delete):
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
    finally:
        finish.set()
        await first
    await editor.hass.async_block_till_done()
    assert await editor.async_get("sun") is None
    assert await editor.async_get("moon") == {"id": "moon"}


async def test_cancelled_tool(editor: IdBasedConfigEditor) -> None:
    """Closing the conversation must not interrupt a pending reload."""
    started = asyncio.Event()
    finish = asyncio.Event()
    applied = asyncio.Event()

    async def reload(action: str, key: str) -> None:
        started.set()
        await finish.wait()
        applied.set()

    editor.post_write_hook = reload
    task = editor.hass.async_create_task(
        async_create_config(editor, "scene", "homeassistant", "moon", {"name": "Moon"})
    )
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    finish.set()
    await editor.hass.async_block_till_done()
    assert applied.is_set()


async def test_unavailable_after_reload(
    editor: IdBasedConfigEditor, entity_registry: er.EntityRegistry
) -> None:
    """A failed validation during reload can leave an unavailable entity."""

    async def reload(action: str, key: str) -> None:
        entry = entity_registry.async_get_or_create(
            "scene", "homeassistant", key, suggested_object_id=key
        )
        editor.hass.states.async_set(entry.entity_id, STATE_UNAVAILABLE)

    editor.post_write_hook = reload
    created = await async_create_config(
        editor, "scene", "homeassistant", "moon", {"name": "Moon"}
    )
    assert created.data["scene_id"] == "moon"
    assert "unavailable" in created.data["warning"]
    updated = await async_update_config(
        editor,
        "homeassistant",
        "scene.moon",
        {"name": "Sun"},
        config_hash("moon", {"id": "moon", "name": "Moon"}),
    )
    assert updated.data["entity_id"] == "scene.moon"
    assert "unavailable" in updated.data["warning"]
