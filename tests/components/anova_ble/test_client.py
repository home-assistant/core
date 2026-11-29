"""Test the Anova Bluetooth protocol client."""

import asyncio
from collections.abc import Callable, Generator
from unittest.mock import AsyncMock, MagicMock, patch

from bleak.exc import BleakError
import pytest

from homeassistant.components.anova_ble import client as client_module
from homeassistant.components.anova_ble.client import (
    CHARACTERISTIC_UUID,
    AnovaBLE,
    AnovaBLEError,
    AnovaBLETemperatureRejectedError,
    AnovaDeviceInfo,
    AnovaState,
    TemperatureUnit,
)

from . import ANOVA_DISCOVERY_INFO


class FakeCooker:
    """Answer commands the way the cooker does, in notifications of 20 bytes."""

    def __init__(self) -> None:
        """Initialize the fake cooker."""
        self.replies: dict[str, str | None] = {
            "status": "running",
            "read unit": "c",
            "read set temp": "56.5",
            "read temp": "55.9",
            "start": "start",
            "stop": "stop",
            "version": "ver 2.7.6",
            "get id card": "anova f56-0123456789a",
        }
        self.set_temp_reply: str | None = None
        self.set_unit_reply: str | None = None
        self.chunk_size = 20
        self.written: list[str] = []
        self.notify: Callable[[object, bytearray], None] | None = None
        self.disconnected: Callable[[object], None] | None = None
        self.connect = MagicMock()
        self.client = MagicMock()
        self.client.is_connected = True
        self.client.start_notify = AsyncMock(side_effect=self._start_notify)
        self.client.write_gatt_char = AsyncMock(side_effect=self._write)
        self.client.disconnect = AsyncMock(side_effect=self._disconnect)

    async def _start_notify(
        self, uuid: str, callback: Callable[[object, bytearray], None]
    ) -> None:
        assert uuid == CHARACTERISTIC_UUID
        self.notify = callback

    async def _write(self, uuid: str, data: bytes, response: bool) -> None:
        assert uuid == CHARACTERISTIC_UUID
        assert response is False
        command = data.decode()
        assert command.endswith("\r")
        command = command[:-1]
        self.written.append(command)
        if command.startswith("set unit "):
            reply: str | None = self.set_unit_reply or command.removeprefix("set unit ")
        elif command.startswith("set temp "):
            reply = self.set_temp_reply or command.removeprefix("set temp ")
        else:
            reply = self.replies[command]
        if reply is not None:
            assert self.notify is not None
            data = f"{reply}\r".encode()
            for start in range(0, len(data), self.chunk_size):
                asyncio.get_running_loop().call_soon(
                    self.notify, None, bytearray(data[start : start + self.chunk_size])
                )

    async def _disconnect(self) -> None:
        self.client.is_connected = False


@pytest.fixture
def cooker() -> Generator[FakeCooker]:
    """Patch connecting to return a fake cooker."""
    fake = FakeCooker()

    async def _connect(
        _client_class: type,
        _device: object,
        _name: str,
        disconnected_callback: Callable[[object], None],
        **kwargs: object,
    ) -> MagicMock:
        fake.disconnected = disconnected_callback
        fake.client.is_connected = True
        return fake.client

    with (
        patch.object(
            client_module, "establish_connection", side_effect=_connect
        ) as connect,
        patch.object(client_module, "CONNECT_SETTLE", 0),
    ):
        fake.connect = connect
        yield fake


@pytest.fixture
def anova() -> AnovaBLE:
    """Return a client for the discovered cooker."""
    return AnovaBLE(ANOVA_DISCOVERY_INFO.device)


async def test_get_state(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test reading the state, reusing one connection."""
    assert await anova.async_get_state() == AnovaState(
        running=True,
        unit=TemperatureUnit.CELSIUS,
        target_temperature=56.5,
        current_temperature=55.9,
    )
    cooker.replies["status"] = "stopped"
    cooker.replies["read unit"] = "F"
    state = await anova.async_get_state()
    assert state.running is False
    assert state.unit is TemperatureUnit.FAHRENHEIT
    assert cooker.connect.call_count == 1
    assert anova.is_connected
    assert anova.address == ANOVA_DISCOVERY_INFO.address


async def test_reply_split_over_notifications(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test a reply split over several notifications is joined."""
    cooker.chunk_size = 3
    state = await anova.async_get_state()
    assert state.running is True
    assert state.target_temperature == 56.5


async def test_get_device_info(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test reading the firmware version and serial number."""
    assert await anova.async_get_device_info() == AnovaDeviceInfo(
        firmware_version="2.7.6", serial_number="f56-0123456789a"
    )


async def test_get_device_info_unexpected_reply(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test an out-of-step reply raises and drops the connection."""
    cooker.replies["version"] = "stopped"
    with pytest.raises(AnovaBLEError, match="expected 'ver '"):
        await anova.async_get_device_info()
    assert not anova.is_connected


async def test_start_stop(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test starting and stopping."""
    await anova.async_start()
    await anova.async_stop()
    assert cooker.written == ["start", "stop"]


@pytest.mark.parametrize(
    ("device_unit", "temperature", "unit", "command"),
    [
        pytest.param("c", 60.0, TemperatureUnit.CELSIUS, "set temp 60.0", id="c"),
        pytest.param("f", 60.0, TemperatureUnit.CELSIUS, "set temp 140.0", id="c_to_f"),
        pytest.param(
            "c", 140.0, TemperatureUnit.FAHRENHEIT, "set temp 60.0", id="f_to_c"
        ),
    ],
)
async def test_set_target_temperature(
    cooker: FakeCooker,
    anova: AnovaBLE,
    device_unit: str,
    temperature: float,
    unit: TemperatureUnit,
    command: str,
) -> None:
    """Test the target is converted to the unit the cooker is set to."""
    cooker.replies["read unit"] = device_unit
    await anova.async_set_target_temperature(temperature, unit)
    assert cooker.written == ["read unit", command]


async def test_set_unit(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test switching the unit."""
    await anova.async_set_unit(TemperatureUnit.FAHRENHEIT)
    assert cooker.written == ["set unit f"]


async def test_set_unit_rejected(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test the cooker keeping its unit raises."""
    cooker.set_unit_reply = "c"
    with pytest.raises(AnovaBLEError, match="kept unit c"):
        await anova.async_set_unit(TemperatureUnit.FAHRENHEIT)


async def test_set_target_temperature_rejected(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test the cooker keeping its old target, as it does when out of range."""
    cooker.set_temp_reply = "56.5"
    with pytest.raises(AnovaBLETemperatureRejectedError, match="kept 56.5"):
        await anova.async_set_target_temperature(150.0, TemperatureUnit.CELSIUS)


@pytest.mark.parametrize(
    ("command", "reply"),
    [
        pytest.param("status", "c", id="status_unit"),
        pytest.param("status", "56.5", id="status_number"),
        pytest.param("read unit", "x", id="unit"),
        pytest.param("read temp", "low water", id="temperature"),
    ],
)
async def test_unexpected_reply(
    cooker: FakeCooker, anova: AnovaBLE, command: str, reply: str
) -> None:
    """Test an unexpected reply raises and drops the out-of-step connection."""
    cooker.replies[command] = reply
    with pytest.raises(AnovaBLEError, match="Unexpected"):
        await anova.async_get_state()
    cooker.client.disconnect.assert_awaited_once()
    assert not anova.is_connected


async def test_low_water_is_not_running(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test the low water alarm reads as not running."""
    cooker.replies["status"] = "low water"
    assert (await anova.async_get_state()).running is False


async def test_lost_link_released_before_reconnect(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test a client whose link dropped is disconnected before connecting again."""
    await anova.async_start()
    cooker.client.is_connected = False
    await anova.async_stop()
    cooker.client.disconnect.assert_awaited_once()
    assert cooker.connect.call_count == 2


async def test_no_reply_disconnects(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test a missing reply closes the connection so a late one is not misread."""
    cooker.replies["status"] = None
    with (
        patch.object(client_module, "COMMAND_TIMEOUT", 0),
        pytest.raises(AnovaBLEError, match="No reply"),
    ):
        await anova.async_get_state()
    cooker.client.disconnect.assert_awaited_once()
    assert not anova.is_connected


async def test_disconnect_while_waiting(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test losing the connection while waiting for a reply raises."""
    cooker.replies["status"] = None
    task = asyncio.create_task(anova.async_get_state())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert cooker.disconnected is not None
    cooker.client.is_connected = False
    cooker.disconnected(None)
    with pytest.raises(AnovaBLEError, match="Disconnected"):
        await task


async def test_unexpected_notification_ignored(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test a notification with no command waiting is ignored."""
    await anova.async_start()
    assert cooker.notify is not None
    cooker.notify(None, bytearray(b"stray\r"))
    assert cooker.disconnected is not None
    cooker.disconnected(None)


@pytest.mark.parametrize(
    "error", [BleakError("boom"), TimeoutError()], ids=["bleak", "timeout"]
)
async def test_connect_error(
    cooker: FakeCooker, anova: AnovaBLE, error: Exception
) -> None:
    """Test a failed connection raises."""
    cooker.connect.side_effect = error
    with pytest.raises(AnovaBLEError, match="Could not connect"):
        await anova.async_start()


async def test_subscribe_error(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test a device without the Anova characteristic raises and is released."""
    cooker.client.start_notify.side_effect = BleakError("no characteristic")
    with pytest.raises(AnovaBLEError, match="not an Anova"):
        await anova.async_start()
    cooker.client.disconnect.assert_awaited_once()


async def test_disconnect(cooker: FakeCooker, anova: AnovaBLE) -> None:
    """Test disconnecting, including errors and when never connected."""
    await anova.async_disconnect()
    cooker.client.disconnect.assert_not_called()

    await anova.async_start()
    cooker.client.disconnect.side_effect = BleakError("boom")
    await anova.async_disconnect()
    assert not anova.is_connected


async def test_set_ble_device_used_for_next_connection(
    cooker: FakeCooker, anova: AnovaBLE
) -> None:
    """Test a newer device, e.g. via a closer proxy, is used to reconnect."""
    new_device = MagicMock(address=ANOVA_DISCOVERY_INFO.address)
    new_device.name = "Anova"
    anova.set_ble_device(new_device)
    await anova.async_start()
    assert cooker.connect.call_args.args[1] is new_device
    assert cooker.connect.call_args.kwargs["ble_device_callback"]() is new_device
