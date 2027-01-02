"""Tests for editing YAML configuration files."""

import asyncio
from pathlib import Path
import threading
from unittest.mock import AsyncMock, call, patch

import probatio
import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_editor, config_validation as cv
from homeassistant.helpers.config_editor import (
    ACTION_CREATE_UPDATE,
    ACTION_DELETE,
    Config,
    IdBasedConfigEditor,
    InvalidConfigKey,
    KeyBasedConfigEditor,
    config_hash,
)
from homeassistant.util import yaml as yaml_util
from homeassistant.util.file import WriteError
from homeassistant.util.yaml.loader import JSON_TYPE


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


@pytest.mark.parametrize("cancellations", [1, 2])
async def test_cancelled_save(
    hass: HomeAssistant,
    editor: KeyBasedConfigEditor,
    config_file: Path,
    post_write_hook: AsyncMock,
    cancellations: int,
) -> None:
    """Test a cancelled save keeps the lock until the file is written."""
    started = threading.Event()
    release = threading.Event()
    read = config_editor._read
    write = config_editor._write
    reads: list[str] = []

    def _read(path: str) -> JSON_TYPE | None:
        reads.append(path)
        return read(path)

    def _slow_write(path: str, data: dict[str, Config]) -> None:
        started.set()
        release.wait()
        write(path, data)

    # A mock would run in the event loop and not in the executor
    with (
        patch("homeassistant.helpers.config_editor._read", _read),
        patch("homeassistant.helpers.config_editor._write", _slow_write),
    ):
        task = hass.async_create_task(editor.async_save("sun", {}))
        try:
            assert await hass.async_add_executor_job(started.wait, 5)
            for _ in range(cancellations):
                task.cancel()
                await asyncio.sleep(0)
            done_before_write = task.done()
            next_save = hass.async_create_task(editor.async_save("moon", {}))
            await asyncio.sleep(0)
            reads_before_write = len(reads)
        finally:
            release.set()
        assert not done_before_write
        # The next save waits for the lock before it reads the file
        assert reads_before_write == 1

        with pytest.raises(asyncio.CancelledError):
            await task
        await next_save

    await hass.async_block_till_done()
    assert yaml_util.parse_yaml(config_file.read_text()) == {"sun": {}, "moon": {}}
    assert post_write_hook.await_args_list == [
        call(ACTION_CREATE_UPDATE, "sun"),
        call(ACTION_CREATE_UPDATE, "moon"),
    ]


async def test_cancelled_save_write_failure(
    hass: HomeAssistant, editor: KeyBasedConfigEditor, post_write_hook: AsyncMock
) -> None:
    """Test a cancelled save that fails to write does not apply the config."""
    started = threading.Event()
    release = threading.Event()

    def _failing_write(path: str, data: dict[str, Config]) -> None:
        started.set()
        release.wait()
        raise WriteError("Boom")

    # A mock would run in the event loop and not in the executor
    with patch("homeassistant.helpers.config_editor._write", _failing_write):
        task = hass.async_create_task(editor.async_save("sun", {}))
        try:
            assert await hass.async_add_executor_job(started.wait, 5)
            task.cancel()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    await hass.async_block_till_done()
    post_write_hook.assert_not_called()


async def test_cancelled_save_hook_in_write_order(
    hass: HomeAssistant, editor: KeyBasedConfigEditor, post_write_hook: AsyncMock
) -> None:
    """Test the hook of a cancelled save waits for the hooks before it."""
    started = threading.Event()
    release_write = threading.Event()
    release_hook = asyncio.Event()
    write = config_editor._write
    events: list[str] = []

    async def _hook(action: str, key: str) -> None:
        events.append(f"start {key}")
        if key == "sun":
            await release_hook.wait()
        events.append(f"end {key}")

    post_write_hook.side_effect = _hook

    def _slow_write(path: str, data: dict[str, Config]) -> None:
        started.set()
        release_write.wait()
        write(path, data)

    await editor.async_save("sun", {})

    # A mock would run in the event loop and not in the executor
    with patch("homeassistant.helpers.config_editor._write", _slow_write):
        task = hass.async_create_task(editor.async_save("moon", {}))
        try:
            assert await hass.async_add_executor_job(started.wait, 5)
            task.cancel()
        finally:
            release_write.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    for _ in range(3):
        await asyncio.sleep(0)
    assert events == ["start sun"]

    release_hook.set()
    await hass.async_block_till_done()
    assert events == ["start sun", "end sun", "start moon", "end moon"]


async def test_post_write_hooks_in_write_order(
    hass: HomeAssistant, editor: KeyBasedConfigEditor, post_write_hook: AsyncMock
) -> None:
    """Test the hook of a write waits for the hooks of the writes before it."""
    release = asyncio.Event()
    events: list[str] = []

    async def _hook(action: str, key: str) -> None:
        events.append(f"start {action} {key}")
        if key == "sun":
            await release.wait()
        events.append(f"end {action} {key}")

    post_write_hook.side_effect = _hook

    await editor.async_save("sun", {})
    await editor.async_save("moon", {})
    await editor.async_delete("moon")
    await asyncio.sleep(0)
    assert events == ["start create_update sun"]

    release.set()
    await hass.async_block_till_done()
    assert events == [
        "start create_update sun",
        "end create_update sun",
        "start create_update moon",
        "end create_update moon",
        "start delete moon",
        "end delete moon",
    ]


async def test_post_write_hooks_per_key(
    hass: HomeAssistant, editor: KeyBasedConfigEditor, post_write_hook: AsyncMock
) -> None:
    """Test the hook of a write waits only for the hooks of the same key."""
    editor.hook_per_key = True
    release = asyncio.Event()
    events: list[str] = []

    async def _hook(action: str, key: str) -> None:
        events.append(f"start {action} {key}")
        if key == "sun":
            await release.wait()
        events.append(f"end {action} {key}")

    post_write_hook.side_effect = _hook

    await editor.async_save("sun", {})
    await editor.async_save("moon", {})
    await editor.async_delete("sun")
    await asyncio.sleep(0)
    assert events == [
        "start create_update sun",
        "start create_update moon",
        "end create_update moon",
    ]

    release.set()
    await hass.async_block_till_done()
    assert events[3:] == [
        "end create_update sun",
        "start delete sun",
        "end delete sun",
    ]
    # The locks of the keys are not kept
    assert not editor._hook_locks


async def test_post_write_hook_error(
    hass: HomeAssistant,
    editor: KeyBasedConfigEditor,
    config_file: Path,
    post_write_hook: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an error of the hook is logged and the next hook runs."""
    post_write_hook.side_effect = [HomeAssistantError("Invalid configuration"), None]

    task = await editor.async_save("sun", {})
    await task
    assert (
        f"The change of sun in {config_file.name} is saved but could not be "
        "applied: Invalid configuration"
    ) in caplog.text

    await (await editor.async_save("moon", {}))
    assert post_write_hook.await_count == 2
    assert yaml_util.parse_yaml(config_file.read_text()) == {"sun": {}, "moon": {}}


async def test_expected_hash(
    hass: HomeAssistant, editor: KeyBasedConfigEditor, post_write_hook: AsyncMock
) -> None:
    """Only change the version of an item that the caller read."""
    await editor.async_save("sun", {"name": "Sun"})
    await hass.async_block_till_done()
    post_write_hook.reset_mock()
    old_hash = config_hash({"name": "Sun"})

    results = await asyncio.gather(
        editor.async_save("sun", {"name": "Sunrise"}, expected_hash=old_hash),
        editor.async_save("sun", {"name": "Sunset"}, expected_hash=old_hash),
        return_exceptions=True,
    )
    assert isinstance(results[0], asyncio.Task)
    assert isinstance(results[1], HomeAssistantError)
    with pytest.raises(HomeAssistantError, match="changed or was deleted"):
        await editor.async_delete("sun", expected_hash=old_hash)
    assert await editor.async_get("sun") == {"name": "Sunrise"}
    await hass.async_block_till_done()
    post_write_hook.assert_awaited_once_with(ACTION_CREATE_UPDATE, "sun")

    new_hash = config_hash({"name": "Sunrise"})
    assert await editor.async_delete("sun", expected_hash=new_hash) == {
        "name": "Sunrise"
    }
    with pytest.raises(HomeAssistantError, match="changed or was deleted"):
        await editor.async_save("sun", {"name": "Sun"}, expected_hash=new_hash)
    assert await editor.async_get("sun") is None


def test_config_hash_key_type() -> None:
    """Tell apart keys that are equal in JSON."""
    assert config_hash({1: "a"}) != config_hash({"1": "a"})
