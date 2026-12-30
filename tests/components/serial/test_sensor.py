"""Tests for the Raw Serial sensor."""

import asyncio
from unittest.mock import Mock, patch

import pytest
from serialx import SerialException

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.setup import async_setup_component

ENTITY_ID = "sensor.serial_sensor"


class MockConnection:
    """A serial connection made of real asyncio streams."""

    def __init__(self) -> None:
        """Initialize the connection."""
        loop = asyncio.get_running_loop()
        self.reader = asyncio.StreamReader()
        self.protocol = asyncio.StreamReaderProtocol(self.reader)
        transport = Mock(spec=asyncio.Transport)
        # Like a real transport, closing it again after an error does nothing
        transport.close.side_effect = lambda: self.disconnect(None)
        self.writer = asyncio.StreamWriter(transport, self.protocol, self.reader, loop)
        self._connected = True

    def disconnect(self, exception: Exception | None) -> None:
        """Close the connection, with an error if it was lost."""
        if self._connected:
            self._connected = False
            self.protocol.connection_lost(exception)


async def wait_for_state(hass: HomeAssistant, expected: str) -> None:
    """Wait until the background reader has set the state."""
    reached = asyncio.Event()

    @callback
    def _state_changed(event: Event[EventStateChangedData]) -> None:
        if (state := event.data["new_state"]) and state.state == expected:
            reached.set()

    unsub = async_track_state_change_event(hass, ENTITY_ID, _state_changed)
    try:
        async with asyncio.timeout(1):
            await reached.wait()
    finally:
        unsub()


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(OSError(5, "device disconnected"), id="os_error"),
        pytest.param(SerialException("device disconnected"), id="serial_exception"),
    ],
)
async def test_reconnect_after_disconnect(
    hass: HomeAssistant, exception: Exception
) -> None:
    """Test the sensor reads again after the device was unplugged."""
    first = MockConnection()
    second = MockConnection()

    with (
        patch(
            "homeassistant.components.serial.sensor.open_serial_connection",
            side_effect=[
                (first.reader, first.writer),
                (second.reader, second.writer),
            ],
        ) as mock_open,
        patch("homeassistant.components.serial.sensor.asyncio.sleep") as mock_sleep,
    ):
        assert await async_setup_component(
            hass,
            SENSOR_DOMAIN,
            {SENSOR_DOMAIN: {"platform": "serial", "serial_port": "/dev/ttyUSB0"}},
        )
        first.reader.feed_data(b"21\n")
        await wait_for_state(hass, "21")

        # The error reaches both the reader and wait_closed()
        first.disconnect(exception)
        second.reader.feed_data(b"22\n")
        await wait_for_state(hass, "22")

        assert mock_open.call_count == 2
        mock_sleep.assert_awaited_once_with(5)

        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
