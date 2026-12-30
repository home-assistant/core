"""Tests for the WLED integration."""

import asyncio
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_load_json_object_fixture
from wled import Device as WLEDDevice, WLEDConnectionClosedError, WLEDConnectionError

from homeassistant.components.wled.const import DOMAIN
from homeassistant.config_entries import SOURCE_IGNORE, ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_load_unload_config_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_wled: AsyncMock
) -> None:
    """Test the WLED configuration entry unloading."""
    connection_connected = asyncio.Future()
    connection_finished = asyncio.Future()

    async def connect(callback: Callable):
        connection_connected.set_result(None)
        await connection_finished

    # Mock out wled.listen with a Future
    mock_wled.listen.side_effect = connect

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await connection_connected

    # Ensure config entry is loaded and are connected
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_wled.connect.call_count == 1
    assert mock_wled.disconnect.call_count == 0

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Ensure everything is cleaned up nicely and are disconnected
    assert mock_wled.disconnect.call_count == 1


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_unload_while_listening(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wled: AsyncMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test unloading ends the WebSocket listener without errors."""
    connection_connected = asyncio.Future()
    connection_closed = asyncio.Future()

    async def listen(callback: Callable) -> None:
        connection_connected.set_result(None)
        await connection_closed

    async def disconnect() -> None:
        # Disconnecting ends the listener, like a closed WebSocket does.
        if not connection_closed.done():
            connection_closed.set_exception(WLEDConnectionClosedError("closed"))

    mock_wled.listen.side_effect = listen
    mock_wled.disconnect.side_effect = disconnect

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    await connection_connected

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert "Unable to remove unknown job listener" not in caplog.text


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_reload_does_not_leak_websocket(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_wled: AsyncMock
) -> None:
    """Test only the new coordinator connects a WebSocket on a reload."""
    connection_closed = hass.loop.create_future()
    device = mock_wled.update.return_value

    async def listen(callback: Callable) -> None:
        nonlocal connection_closed
        connection_closed = hass.loop.create_future()
        await connection_closed

    async def disconnect() -> None:
        if not connection_closed.done():
            connection_closed.set_exception(WLEDConnectionClosedError("closed"))
        # Closing takes a moment, in which the listener ends.
        await asyncio.sleep(0)

    async def update() -> WLEDDevice:
        # Fetching takes longer than the rest of the unload.
        await asyncio.sleep(0.01)
        return device

    mock_wled.listen.side_effect = listen
    mock_wled.disconnect.side_effect = disconnect
    mock_wled.update.side_effect = update

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_wled.update.call_count == 1
    assert mock_wled.connect.call_count == 1

    for reloads in range(1, 4):
        await hass.config_entries.async_reload(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert mock_config_entry.state is ConfigEntryState.LOADED
        assert mock_wled.update.call_count == 1 + reloads
        assert mock_wled.connect.call_count == 1 + reloads


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_unload_during_refresh_stays_unloaded(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_wled: AsyncMock
) -> None:
    """Test a refresh that outlives the unload does not reconnect or reload."""
    connection_closed = hass.loop.create_future()
    refresh_started = asyncio.Event()
    device_responds = asyncio.Event()
    device = mock_wled.update.return_value

    async def listen(callback: Callable) -> None:
        await connection_closed

    async def update() -> WLEDDevice:
        refresh_started.set()
        await device_responds.wait()
        return device

    mock_wled.listen.side_effect = listen

    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_wled.connect.call_count == 1

    # The device closes the WebSocket, which makes the coordinator refresh.
    mock_wled.update.side_effect = update
    connection_closed.set_exception(WLEDConnectionClosedError("closed"))
    await refresh_started.wait()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    # A changed LED setup reloads a loaded entry.
    data = await async_load_json_object_fixture(hass, "rgb_websocket.json", DOMAIN)
    data["info"]["leds"]["seglc"] = [3]
    device.update_from_dict(data)
    device_responds.set()
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    assert mock_wled.connect.call_count == 1


@patch(
    "homeassistant.components.wled.coordinator.WLED.request",
    side_effect=WLEDConnectionError,
)
async def test_config_entry_not_ready(
    mock_request: MagicMock, hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the WLED configuration entry not ready."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_request.call_count == 1
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.fixture
def config_entry_v1() -> MockConfigEntry:
    """Return a WLED config entry at version 1.0 with a specific MAC."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "192.168.1.123"},
        unique_id="AABBCCDDEEFF",
        minor_version=1,
    )


@pytest.mark.usefixtures("mock_setup_entry", "mock_wled")
async def test_migrate_entry_future_version_is_downgrade(
    hass: HomeAssistant,
) -> None:
    """Return False when user downgraded from a future version."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="WLED Future",
        unique_id="AABBCCDDEEFF",
        version=2,
        minor_version=0,
        data={CONF_HOST: "wled.local"},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert result is False
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert entry.version == 2
    assert entry.minor_version == 0
    assert entry.unique_id == "AABBCCDDEEFF"


@pytest.mark.usefixtures("mock_setup_entry", "mock_wled")
async def test_migrate_entry_v1_to_1_2_no_duplicates(
    hass: HomeAssistant, config_entry_v1: MockConfigEntry
) -> None:
    """Migrate from 1.x to 1.2 when there are no other entries with same MAC."""
    config_entry_v1.add_to_hass(hass)

    result = await hass.config_entries.async_setup(config_entry_v1.entry_id)
    await hass.async_block_till_done()

    assert result is True
    assert config_entry_v1.state is ConfigEntryState.LOADED
    assert config_entry_v1.version == 1
    assert config_entry_v1.minor_version == 2
    assert config_entry_v1.unique_id == "aabbccddeeff"


@pytest.mark.usefixtures("mock_setup_entry", "mock_wled")
async def test_migrate_entry_v1_with_ignored_duplicates(
    hass: HomeAssistant, config_entry_v1: MockConfigEntry
) -> None:
    """Remove ignored entries with the same MAC and then migrate."""
    config_entry_v1.add_to_hass(hass)

    ignored_1 = MockConfigEntry(
        domain=DOMAIN,
        title="Ignored 1",
        unique_id="aabbccddeeff",
        source=SOURCE_IGNORE,
        version=1,
        minor_version=0,
        data={"host": "wled-ignored-1.local"},
    )
    ignored_2 = MockConfigEntry(
        domain=DOMAIN,
        title="Ignored 2",
        unique_id="aa:bb:cc:dd:ee:ff",
        source=SOURCE_IGNORE,
        version=1,
        minor_version=0,
        data={"host": "wled-ignored-2.local"},
    )

    ignored_1.add_to_hass(hass)
    ignored_2.add_to_hass(hass)

    result = await hass.config_entries.async_setup(config_entry_v1.entry_id)
    await hass.async_block_till_done()

    assert result is True
    assert config_entry_v1.state is ConfigEntryState.LOADED
    assert config_entry_v1.version == 1
    assert config_entry_v1.minor_version == 2
    assert config_entry_v1.unique_id == "aabbccddeeff"

    assert ignored_1.state is ConfigEntryState.NOT_LOADED
    assert ignored_2.state is ConfigEntryState.NOT_LOADED
    assert hass.config_entries.async_get_entry(ignored_1.entry_id) is None
    assert hass.config_entries.async_get_entry(ignored_2.entry_id) is None


@pytest.mark.usefixtures("mock_setup_entry", "mock_wled")
async def test_migrate_entry_v1_with_non_ignored_duplicate_aborts(
    hass: HomeAssistant,
    config_entry_v1: MockConfigEntry,
) -> None:
    """Abort migration when there is another non-ignored entry with the same MAC."""
    config_entry_v1.add_to_hass(hass)

    duplicate_active = MockConfigEntry(
        domain=DOMAIN,
        title="Active duplicate",
        unique_id="aabbccddeeff",
        version=1,
        minor_version=0,
        data={"host": "wled-duplicate.local"},
    )
    duplicate_active.add_to_hass(hass)

    result = await hass.config_entries.async_setup(config_entry_v1.entry_id)
    await hass.async_block_till_done()

    assert result is False
    assert config_entry_v1.state is ConfigEntryState.MIGRATION_ERROR
    assert config_entry_v1.version == 1
    assert config_entry_v1.minor_version == 1
    assert config_entry_v1.unique_id == "AABBCCDDEEFF"
    assert config_entry_v1.reason == (
        "Multiple WLED configuration entries exist for MAC address aabbccddeeff,"
        " remove the duplicates to migrate"
    )


@pytest.mark.usefixtures("mock_setup_entry", "mock_wled")
async def test_migrate_entry_already_at_1_2_is_noop(
    hass: HomeAssistant,
) -> None:
    """Do nothing when entry is already at version 1.2."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="WLED Already 1.2",
        unique_id="aabbccddeeff",
        version=1,
        minor_version=2,
        data={"host": "wled.local"},
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert result is True
    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 1
    assert entry.minor_version == 2
    assert entry.unique_id == "aabbccddeeff"
