"""Tests for editing YAML configuration files."""

import asyncio
from pathlib import Path
import threading
from unittest.mock import AsyncMock, call, patch

import probatio
import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.config_editor import (
    ACTION_CREATE_UPDATE,
    ACTION_DELETE,
    IdBasedConfigEditor,
    InvalidConfigKey,
    KeyBasedConfigEditor,
    config_hash,
)
from homeassistant.util import yaml as yaml_util
from homeassistant.util.file import WriteError, write_utf8_file_atomic


@pytest.fixture
def config_file(hass: HomeAssistant, tmp_path: Path) -> Path:
    """Keep all edits in the test's temporary directory."""
    hass.config.config_dir = str(tmp_path)
    return tmp_path / "items.yaml"


@pytest.fixture
def post_write_hook() -> AsyncMock:
    """Track notifications after successful edits."""
    return AsyncMock()


@pytest.fixture
def editor(
    hass: HomeAssistant, config_file: Path, post_write_hook: AsyncMock
) -> KeyBasedConfigEditor:
    """Edit a mapping of items keyed by slug."""
    return KeyBasedConfigEditor(
        hass, config_file.name, cv.slug, AsyncMock(), post_write_hook
    )


async def test_key_based_edits(
    hass: HomeAssistant,
    editor: KeyBasedConfigEditor,
    config_file: Path,
    post_write_hook: AsyncMock,
) -> None:
    """Replace items without saving schema defaults and notify after each write."""
    assert await editor.async_get("sun") is None
    assert await editor.async_delete("sun") is None
    assert not config_file.exists()

    validate = AsyncMock(return_value={"name": "Sun", "enabled": True})
    editor.async_validate = validate
    await editor.async_save("sun", {"name": "Sun"})
    validate.assert_awaited_once_with(hass, "sun", {"name": "Sun"})
    assert yaml_util.parse_yaml(config_file.read_text()) == {"sun": {"name": "Sun"}}

    await editor.async_save("sun", {"description": "Updated"})
    assert await editor.async_get("sun") == {"description": "Updated"}
    assert await editor.async_delete("sun") == {"description": "Updated"}
    assert yaml_util.parse_yaml(config_file.read_text()) == {}

    await hass.async_block_till_done()
    assert post_write_hook.await_args_list == [
        call(ACTION_CREATE_UPDATE, "sun"),
        call(ACTION_CREATE_UPDATE, "sun"),
        call(ACTION_DELETE, "sun"),
    ]


async def test_id_based_edits(hass: HomeAssistant, config_file: Path) -> None:
    """Keep the order of items and fields when replacing an item by ID."""
    editor = IdBasedConfigEditor(
        hass,
        config_file.name,
        cv.string,
        AsyncMock(),
        AsyncMock(),
        key_order=("name", "description"),
    )
    await editor.async_save("sun", {"name": "Sun", "old": True})
    await editor.async_save("moon", {"name": "Moon"})
    value = {"extra": 1, "description": "Updated", "name": "Sun"}
    await editor.async_save("sun", value)

    sun, moon = yaml_util.parse_yaml(config_file.read_text())
    assert sun == {"id": "sun", **value}
    assert list(sun) == ["id", "name", "description", "extra"]
    assert moon == {"id": "moon", "name": "Moon"}
    assert await editor.async_get("sun") == sun
    assert await editor.async_delete("moon") == moon
    assert await editor.async_delete("moon") is None
    assert await editor.async_get("moon") is None
    assert yaml_util.parse_yaml(config_file.read_text()) == [sun]


async def test_missing_id(hass: HomeAssistant, config_file: Path) -> None:
    """Assign a stable ID to a manually added item on the next save."""
    config_file.write_text("- name: Sun\n")
    editor = IdBasedConfigEditor(
        hass, config_file.name, cv.string, AsyncMock(), AsyncMock(), key_order=("name",)
    )
    await editor.async_save("moon", {"name": "Moon"})
    sun, _ = yaml_util.parse_yaml(config_file.read_text())
    assert sun["id"]
    await editor.async_save("moon", {"name": "New moon"})
    assert await editor.async_get(sun["id"]) == {"name": "Sun", "id": sun["id"]}


async def test_validation_failure(
    editor: KeyBasedConfigEditor, config_file: Path, post_write_hook: AsyncMock
) -> None:
    """Reject invalid keys before validating data and leave the file unchanged."""
    config_file.write_text("sun: {name: Sun}\n")
    validate = AsyncMock(side_effect=probatio.Invalid("Missing name"))
    editor.async_validate = validate

    with pytest.raises(InvalidConfigKey):
        await editor.async_save("Bad key", {})
    validate.assert_not_awaited()
    with pytest.raises(probatio.Invalid, match="Missing name"):
        await editor.async_save("sun", {})

    assert config_file.read_text() == "sun: {name: Sun}\n"
    post_write_hook.assert_not_called()


async def test_write_failure(
    editor: KeyBasedConfigEditor, config_file: Path, post_write_hook: AsyncMock
) -> None:
    """Propagate write errors without notifying the integration."""
    config_file.write_text("sun: {}\n")
    with (
        patch(
            "homeassistant.helpers.config_editor.write_utf8_file_atomic",
            side_effect=WriteError("disk full"),
        ),
        pytest.raises(WriteError, match="disk full"),
    ):
        await editor.async_save("sun", {"name": "Updated"})

    post_write_hook.assert_not_called()
    assert await editor.async_get("sun") == {}


async def test_concurrent_edits(
    editor: KeyBasedConfigEditor, config_file: Path
) -> None:
    """A save and a deletion of different items must both persist."""
    config_file.write_text("sun: {}\n")
    await asyncio.gather(editor.async_save("moon", {}), editor.async_delete("sun"))
    assert yaml_util.parse_yaml(config_file.read_text()) == {"moon": {}}


async def test_guarded_save(
    hass: HomeAssistant,
    editor: KeyBasedConfigEditor,
    post_write_hook: AsyncMock,
) -> None:
    """Two callers reading the same item cannot overwrite each other's edits."""
    initial = {"name": "Sun", "sequence": [{"delay": 1}]}
    await editor.async_save("sun", initial, expected_hash=None)
    revision = config_hash("sun", initial)
    assert len(revision) == 12
    assert revision == config_hash("sun", dict(reversed(initial.items())))
    with pytest.raises(HomeAssistantError, match="already exists"):
        await editor.async_save("sun", {}, expected_hash=None)

    await editor.async_save("moon", {}, expected_hash=None)
    await hass.async_block_till_done()
    post_write_hook.reset_mock()
    changes = [{"name": "Sunrise"}, {"name": "Sunset"}]
    results = await asyncio.gather(
        *(editor.async_save("sun", value, expected_hash=revision) for value in changes),
        return_exceptions=True,
    )
    assert results.count(None) == 1
    winner = results.index(None)
    assert isinstance(results[1 - winner], HomeAssistantError)
    assert await editor.async_get("sun") == changes[winner]
    await hass.async_block_till_done()
    post_write_hook.assert_awaited_once_with(ACTION_CREATE_UPDATE, "sun")

    await editor.async_delete("sun")
    with pytest.raises(HomeAssistantError, match="changed or was deleted"):
        await editor.async_save(
            "sun", initial, expected_hash=config_hash("sun", changes[winner])
        )
    assert await editor.async_get("sun") is None


async def test_variable_order(editor: KeyBasedConfigEditor) -> None:
    """Reordering variables invalidates prior revisions for writes and deletes."""
    original = {"variables": {"a": 1, "b": "{{ a | default(0) }}"}}
    revision = config_hash("item", original)
    current = {"variables": dict(reversed(original["variables"].items()))}
    await editor.async_save("item", current)
    with pytest.raises(HomeAssistantError, match="changed"):
        await editor.async_save("item", original, expected_hash=revision)
    with pytest.raises(HomeAssistantError, match="changed"):
        await editor.async_delete("item", expected_hash=revision)
    assert await editor.async_get("item") == current


async def test_shutdown_during_guarded_write(
    hass: HomeAssistant, editor: KeyBasedConfigEditor
) -> None:
    """A queued reader must wait for the file write even if shutdown cancels the commit."""
    started = asyncio.Event()
    finish = threading.Event()

    def write(path: str, data: str) -> None:
        hass.loop.call_soon_threadsafe(started.set)
        assert finish.wait(10)
        write_utf8_file_atomic(path, data)

    with patch("homeassistant.helpers.config_editor.write_utf8_file_atomic", write):
        save = hass.async_create_task(editor.async_save("sun", {}, expected_hash=None))
        await started.wait()
        try:
            reader = asyncio.create_task(editor.async_get("sun"))
            await hass.async_stop(force=True)
            with pytest.raises(asyncio.CancelledError):
                await save
        finally:
            finish.set()
        assert await reader == {}


async def test_serialized_reload(editor: KeyBasedConfigEditor) -> None:
    """A second save cannot overtake a pending reload."""
    started = asyncio.Event()
    finish = asyncio.Event()
    calls: list[str] = []

    async def reload(action: str, key: str) -> None:
        calls.append(key)
        started.set()
        await finish.wait()

    editor.post_write_hook = reload
    first = editor.hass.async_create_task(
        editor.async_save("first", {}, expected_hash=None)
    )
    await started.wait()
    with patch.object(
        KeyBasedConfigEditor, "_async_read", wraps=editor._async_read
    ) as read:
        try:
            # Eager start runs the second save up to its first blocking await.
            second = editor.hass.async_create_task(
                editor.async_save("second", {}, expected_hash=None), eager_start=True
            )
            read.assert_not_awaited()
            assert not first.done()
        finally:
            finish.set()
        await asyncio.gather(first, second)
        read.assert_awaited_once()
    assert calls == ["first", "second"]


async def test_unconditional_save_schedules_reload(
    editor: KeyBasedConfigEditor,
) -> None:
    """HTTP saves can return while the integration reloads."""
    started = asyncio.Event()
    finish = asyncio.Event()

    async def reload(action: str, key: str) -> None:
        started.set()
        await finish.wait()

    editor.post_write_hook = reload
    save = editor.hass.async_create_task(editor.async_save("first", {}))
    await started.wait()
    try:
        assert save.done()
    finally:
        finish.set()
    await save


async def test_create_with_null_value(
    editor: KeyBasedConfigEditor, config_file: Path
) -> None:
    """An empty YAML value still reserves its key."""
    config_file.write_text("moon:\n")
    with pytest.raises(HomeAssistantError, match="already exists"):
        await editor.async_save("moon", {"alias": "Moon"}, expected_hash=None)
    assert config_file.read_text() == "moon:\n"


async def test_create_with_empty_list(
    editor: KeyBasedConfigEditor, config_file: Path
) -> None:
    """Only unconditional writes treat an empty list as an empty mapping."""
    config_file.write_text("[]")
    with pytest.raises(HomeAssistantError, match="Expected a mapping"):
        await editor.async_save("moon", {}, expected_hash=None)
    assert config_file.read_text() == "[]"

    await editor.async_save("moon", {})
    assert await editor.async_get("moon") == {}
