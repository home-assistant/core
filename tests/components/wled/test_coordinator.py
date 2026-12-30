"""Tests for the coordinator of the WLED integration."""

import asyncio
from collections.abc import Callable
from copy import deepcopy
import logging
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_load_json_object_fixture,
)
from wled import (
    Device as WLEDDevice,
    WLEDConnectionClosedError,
    WLEDConnectionError,
    WLEDError,
    WLEDUnsupportedVersionError,
)

from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.components.wled.const import DOMAIN, SCAN_INTERVAL
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    EVENT_HOMEASSISTANT_STOP,
    EVENT_STATE_CHANGED,
    SERVICE_TURN_OFF,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import REQUEST_REFRESH_DEFAULT_COOLDOWN


async def test_not_supporting_websocket(
    hass: HomeAssistant, init_integration: MockConfigEntry, mock_wled: MagicMock
) -> None:
    """Ensure no WebSocket attempt is made if non-WebSocket device."""
    assert mock_wled.connect.call_count == 0


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_websocket_already_connected(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ensure no a second WebSocket connection is made, if already connected."""
    assert mock_wled.connect.call_count == 1

    mock_wled.connected = True

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_wled.connect.call_count == 1


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_websocket_connect_error_no_listen(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ensure we don't start listening if WebSocket connection failed."""
    assert mock_wled.connect.call_count == 1
    assert mock_wled.listen.call_count == 1

    mock_wled.connect.side_effect = WLEDConnectionError
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_wled.connect.call_count == 2
    assert mock_wled.listen.call_count == 1


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_websocket(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test WebSocket connection."""
    state = hass.states.get("light.wled_websocket")
    assert state
    assert state.state == STATE_ON

    # There is no Future in place yet...
    assert mock_wled.connect.call_count == 1
    assert mock_wled.listen.call_count == 1
    assert mock_wled.disconnect.call_count == 1

    connection_connected = asyncio.Future()
    connection_finished = asyncio.Future()

    async def connect(callback: Callable[[WLEDDevice], None]):
        connection_connected.set_result(callback)
        await connection_finished

    # Mock out wled.listen with a Future
    mock_wled.listen.side_effect = connect

    # Mock out the event bus
    mock_bus = MagicMock()
    hass.bus = mock_bus

    # Next refresh it should connect
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    callback = await connection_connected

    # Connected to WebSocket, disconnect not called
    # listening for Home Assistant to stop
    assert mock_wled.connect.call_count == 2
    assert mock_wled.listen.call_count == 2
    assert mock_wled.disconnect.call_count == 1
    assert mock_bus.async_listen_once.call_count == 1
    assert (
        mock_bus.async_listen_once.call_args_list[0][0][0] == EVENT_HOMEASSISTANT_STOP
    )
    assert (
        mock_bus.async_listen_once.call_args_list[0][0][1].__name__ == "close_websocket"
    )
    assert mock_bus.async_listen_once.return_value.call_count == 0

    # Send update from WebSocket
    # Note we may still update() during websocket setup
    # so update it too.
    mock_wled.update.return_value.state.on = False
    updated_device = deepcopy(mock_wled.update.return_value)
    callback(updated_device)
    await hass.async_block_till_done()

    # Check if entity updated
    state = hass.states.get("light.wled_websocket")
    assert state
    assert state.state == STATE_OFF

    # Listening for changes on websocket, polling is suspended
    num_updates_before_websocket = mock_wled.update.call_count
    for _scans in range(4):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert mock_wled.update.call_count == num_updates_before_websocket

    # Resolve Future with a closed connection.
    connection_finished.set_exception(WLEDConnectionClosedError)
    await hass.async_block_till_done()

    # Disconnect called, unsubbed Home Assistant stop listener
    assert mock_wled.disconnect.call_count == 2
    assert mock_bus.async_listen_once.return_value.call_count == 1

    # Light still available, as polling takes over
    state = hass.states.get("light.wled_websocket")
    assert state
    assert state.state == STATE_OFF


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_websocket_command_connection_error_recovers(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failed command resumes polling and recovers while WS is connected."""
    connection_connected = asyncio.Future()
    connection_finished = asyncio.Future()

    async def connect(callback: Callable[[WLEDDevice], None]):
        connection_connected.set_result(callback)
        await connection_finished

    mock_wled.listen.side_effect = connect

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await connection_connected
    mock_wled.connected = True
    await hass.async_block_till_done()

    caplog.set_level(logging.INFO)
    mock_wled.master.side_effect = WLEDConnectionError("Connection lost")
    mock_wled.segment.side_effect = WLEDConnectionError("Connection lost")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: "light.wled_websocket"},
            blocking=True,
        )

    assert (state := hass.states.get("light.wled_websocket"))
    assert state.state == STATE_UNAVAILABLE
    assert "Error requesting wled data: Connection lost" in caplog.text

    # Polling resumed and marks the device available again on the next poll
    num_updates = mock_wled.update.call_count
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_wled.update.call_count == num_updates + 1
    assert (state := hass.states.get("light.wled_websocket"))
    assert state.state == STATE_ON
    assert "Fetching wled data recovered" in caplog.text

    # The WebSocket is still connected, so polling is suspended again
    for _scans in range(4):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert mock_wled.update.call_count == num_updates + 1

    connection_finished.set_exception(WLEDConnectionClosedError)
    await hass.async_block_till_done()


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_websocket_command_connection_error_recovers_on_ws_push(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a WebSocket push cancels recovery polling and restores availability."""
    connection_connected = asyncio.Future()
    connection_finished = asyncio.Future()

    async def connect(callback: Callable[[WLEDDevice], None]):
        connection_connected.set_result(callback)
        await connection_finished

    mock_wled.listen.side_effect = connect

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    callback = await connection_connected
    mock_wled.connected = True
    await hass.async_block_till_done()

    mock_wled.master.side_effect = WLEDConnectionError
    mock_wled.segment.side_effect = WLEDConnectionError
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: "light.wled_websocket"},
            blocking=True,
        )

    assert (state := hass.states.get("light.wled_websocket"))
    assert state.state == STATE_UNAVAILABLE

    # A WebSocket push restores availability and suspends polling again
    num_updates = mock_wled.update.call_count
    callback(deepcopy(mock_wled.update.return_value))
    await hass.async_block_till_done()

    assert (state := hass.states.get("light.wled_websocket"))
    assert state.state == STATE_ON

    for _scans in range(4):
        freezer.tick(SCAN_INTERVAL)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
    assert mock_wled.update.call_count == num_updates

    connection_finished.set_exception(WLEDConnectionClosedError)
    await hass.async_block_till_done()


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_websocket_push_during_failed_recovery_poll_keeps_polling(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test polling stays active if a WS push overlaps a recovery poll that fails."""
    connection_connected = asyncio.Future()
    connection_finished = asyncio.Future()

    async def connect(callback: Callable[[WLEDDevice], None]):
        connection_connected.set_result(callback)
        await connection_finished

    mock_wled.listen.side_effect = connect

    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    callback = await connection_connected
    mock_wled.connected = True
    await hass.async_block_till_done()

    mock_wled.master.side_effect = WLEDConnectionError
    mock_wled.segment.side_effect = WLEDConnectionError
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            LIGHT_DOMAIN,
            SERVICE_TURN_OFF,
            {ATTR_ENTITY_ID: "light.wled_websocket"},
            blocking=True,
        )

    assert (state := hass.states.get("light.wled_websocket"))
    assert state.state == STATE_UNAVAILABLE

    # Start a recovery poll that pauses mid-flight; deliver a WS push while it
    # is pending (clearing update_interval), then fail the in-flight poll.
    poll_started = asyncio.Event()
    finish_poll = asyncio.Future[None]()
    device_data = deepcopy(mock_wled.update.return_value)

    async def slow_failing_update() -> WLEDDevice:
        poll_started.set()
        await finish_poll
        raise WLEDConnectionError

    mock_wled.update.side_effect = slow_failing_update
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await poll_started.wait()

    callback(deepcopy(device_data))
    finish_poll.set_result(None)
    await hass.async_block_till_done()

    assert (state := hass.states.get("light.wled_websocket"))
    assert state.state == STATE_UNAVAILABLE

    # Polling was restored on UpdateFailed, so the next poll recovers availability
    mock_wled.update.side_effect = None
    mock_wled.update.return_value = device_data
    num_updates = mock_wled.update.call_count
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert mock_wled.update.call_count == num_updates + 1
    assert (state := hass.states.get("light.wled_websocket"))
    assert state.state == STATE_ON

    connection_finished.set_exception(WLEDConnectionClosedError)
    await hass.async_block_till_done()


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_websocket_error(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test WebSocket connection erroring out, marking lights unavailable."""
    state = hass.states.get("light.wled_websocket")
    assert state
    assert state.state == STATE_ON

    connection_connected = asyncio.Future()
    connection_finished = asyncio.Future()

    async def connect(callback: Callable[[WLEDDevice], None]):
        connection_connected.set_result(None)
        await connection_finished

    mock_wled.listen.side_effect = connect
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await connection_connected

    # Resolve listen() with an error. This causes polling
    # to take over so fail polling update() too
    mock_wled.update.side_effect = WLEDError
    mock_wled.listen.side_effect = WLEDError
    connection_finished.set_exception(WLEDError)
    await hass.async_block_till_done()

    # Light no longer available as an error occurred
    # and polling couldn't take over.
    state = hass.states.get("light.wled_websocket")
    assert state
    assert state.state == STATE_UNAVAILABLE

    # Light becomes available after polling takes over
    mock_wled.update.side_effect = None
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    state = hass.states.get("light.wled_websocket")
    assert state
    assert state.state == STATE_ON


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
@pytest.mark.parametrize(
    ("update_error", "expected_states"),
    [
        pytest.param(None, [], id="polling_works"),
        pytest.param(WLEDConnectionError, [STATE_UNAVAILABLE], id="device_unreachable"),
    ],
)
async def test_websocket_closed(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
    freezer: FrozenDateTimeFactory,
    update_error: type[WLEDError] | None,
    expected_states: list[str],
) -> None:
    """Test a closed WebSocket only marks lights unavailable if polling fails."""
    connection_connected = asyncio.Future()
    connection_finished = asyncio.Future()

    async def connect(callback: Callable[[WLEDDevice], None]):
        connection_connected.set_result(None)
        await connection_finished

    mock_wled.listen.side_effect = connect
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await connection_connected

    # Catch a brief unavailable state, not just the final one
    events = async_capture_events(hass, EVENT_STATE_CHANGED)
    mock_wled.update.side_effect = update_error
    # Keep polling in charge instead of reconnecting the WebSocket
    mock_wled.connect.side_effect = WLEDConnectionError
    connection_finished.set_exception(WLEDConnectionClosedError)
    await hass.async_block_till_done()

    # Let the debounced refresh after the close run
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert [
        event.data["new_state"].state
        for event in events
        if event.data["entity_id"] == "light.wled_websocket"
    ] == expected_states


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_websocket_disconnect_on_home_assistant_stop(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ensure WebSocket is disconnected when Home Assistant stops."""
    assert mock_wled.disconnect.call_count == 1
    connection_connected = asyncio.Future()
    connection_finished = asyncio.Future()

    async def connect(callback: Callable[[WLEDDevice], None]):
        connection_connected.set_result(None)
        await connection_finished

    mock_wled.listen.side_effect = connect
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await connection_connected

    assert mock_wled.disconnect.call_count == 1

    hass.bus.fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    await hass.async_block_till_done()
    assert mock_wled.disconnect.call_count == 2


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_websocket_not_reconnected_when_home_assistant_stops(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ensure the WebSocket closed on stop is not reconnected by the next poll.

    A reconnected WebSocket has no stop listener, so it outlives the stop and
    gets closed with the shared client session, after which its poll fails.
    """
    connection_connected = asyncio.Future()
    connection_finished = asyncio.Future()

    async def listen(callback: Callable[[WLEDDevice], None]) -> None:
        connection_connected.set_result(None)
        await connection_finished

    async def disconnect() -> None:
        if not connection_finished.done():
            connection_finished.set_exception(WLEDConnectionClosedError)

    mock_wled.listen.side_effect = listen
    mock_wled.disconnect.side_effect = disconnect
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await connection_connected
    assert mock_wled.connect.call_count == 2
    update_count = mock_wled.update.call_count

    hass.set_state(CoreState.stopping)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    # Let the debounced refresh after the close run.
    freezer.tick(REQUEST_REFRESH_DEFAULT_COOLDOWN)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    # Polling took over once the WebSocket closed, without reconnecting it
    assert mock_wled.update.call_count == update_count + 1
    assert mock_wled.connect.call_count == 2


async def test_fail_when_other_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wled: MagicMock,
) -> None:
    """Ensure entry fails to setup when mac mismatch."""
    device = mock_wled.update.return_value
    device.info.mac_address = "invalid"

    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.reason
    assert (
        "MAC address does not match the configured device." in mock_config_entry.reason
    )


async def test_fail_when_unsupported_version(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_wled: MagicMock,
) -> None:
    """Ensure entry fails to setup when unsupported version."""
    mock_wled.update.side_effect = WLEDUnsupportedVersionError(
        "Unsupported firmware version 0.14.0-b1. Minimum required version is 0.14.0. "
        "Please update your WLED device."
    )

    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert mock_config_entry.reason
    assert (
        "The WLED device's firmware version is not supported:"
        in mock_config_entry.reason
    )
    assert "0.14.0-b1" in mock_config_entry.reason


@pytest.mark.parametrize("device_fixture", ["rgb_websocket"])
async def test_websocket_update_with_other_led_setup(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_wled: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Ensure an LED setup change pushed over the WebSocket sets up again."""
    connection_connected = asyncio.Future()
    connection_finished = asyncio.Future()
    push: Callable[[WLEDDevice], None] | None = None

    async def connect(callback: Callable[[WLEDDevice], None]):
        nonlocal push
        push = callback
        connection_connected.set_result(None)
        await connection_finished

    mock_wled.listen.side_effect = connect
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await connection_connected
    assert push is not None

    # The segment is now on an RGBW output; the library updates in place.
    data = await async_load_json_object_fixture(hass, "rgb_websocket.json", DOMAIN)
    data["info"]["leds"]["seglc"] = [3]
    device = mock_wled.update.return_value
    device.update_from_dict(data)
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        push(device)

    reload.assert_called_once_with(init_integration.entry_id)
    connection_finished.set_result(None)
