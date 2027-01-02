"""Test the INKBIRD select platform."""

import asyncio
from collections.abc import Generator
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from bleak.exc import BleakError
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_test_home_assistant,
)
from pytest_homeassistant.components.bluetooth import (
    inject_bluetooth_service_info_bleak,
    patch_all_discovered_devices,
    patch_bluetooth_time,
)

from homeassistant.components.bluetooth import (
    DOMAIN as BLUETOOTH_DOMAIN,
    MONOTONIC_TIME,
    BluetoothServiceInfoBleak,
)
from homeassistant.components.bluetooth.const import (
    FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS,
    UNAVAILABLE_TRACK_SECONDS,
)
from homeassistant.components.inkbird.const import CONF_DEVICE_TYPE, DOMAIN
from homeassistant.components.inkbird.coordinator import FALLBACK_POLL_INTERVAL
from homeassistant.components.select import (
    DOMAIN as SELECT_DOMAIN,
    SelectEntityCapabilityAttribute,
    SelectService,
    SelectServiceArgument,
)
from homeassistant.const import STATE_UNAVAILABLE, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from . import IAM_T1_SERVICE_INFO

ENTITY_ID = "select.iam_t1_ae7b_sampling_interval"
OPTIONS = ["1", "2", "5", "10"]
REQUEST = bytes.fromhex("55aa0906010f")


def _interval_frame(code: int) -> bytes:
    """Return the IAM-T1's interval frame for an interval code."""
    frame = bytearray.fromhex("55aa020b0400000001a4b5")
    frame[4] = code
    frame[-1] = sum(frame[:-1]) & 0xFF
    return bytes(frame)


def _mock_client(interval_code: int = 0x04) -> MagicMock:
    """Return a client that answers like an IAM-T1 and echoes setting writes."""
    callbacks: list[Any] = []
    interval = [_interval_frame(interval_code)]

    async def start_notify(_uuid: Any, callback: Any) -> None:
        callbacks.append(callback)

    async def write_gatt_char(_uuid: Any, data: bytes, response: bool) -> None:
        if data != REQUEST:
            interval[0] = data
        for frame in (
            [
                bytes.fromhex("55aa01100000e80136035103d1010159"),
                interval[0],
                bytes.fromhex("55aa050c013c0000015a00a8"),
            ]
            if data == REQUEST
            else [data]
        ):
            callbacks[-1](MagicMock(), bytearray(frame))

    return MagicMock(
        start_notify=AsyncMock(side_effect=start_notify),
        write_gatt_char=AsyncMock(side_effect=write_gatt_char),
        disconnect=AsyncMock(),
    )


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Patch the Bluetooth connection with a mocked IAM-T1."""
    client = _mock_client()
    with patch("inkbird_ble.parser.establish_connection", return_value=client):
        yield client


def _advertise(hass: HomeAssistant, at: float) -> None:
    """Inject the IAM-T1's unchanged advertisement, seen at ``at``."""
    info = IAM_T1_SERVICE_INFO
    inject_bluetooth_service_info_bleak(
        hass,
        BluetoothServiceInfoBleak(
            name=info.name,
            address=info.address,
            rssi=info.rssi,
            manufacturer_data=info.manufacturer_data,
            service_data=info.service_data,
            service_uuids=info.service_uuids,
            source=info.source,
            device=info.device,
            advertisement=None,
            connectable=True,
            time=at,
            tx_power=0,
        ),
    )


async def _setup_iam_t1(hass: HomeAssistant) -> None:
    """Set up an IAM-T1, which is polled once it is seen."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="62:00:A1:3C:AE:7B",
        data={CONF_DEVICE_TYPE: "IAM-T1"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    _advertise(hass, MONOTONIC_TIME())
    await hass.async_block_till_done()


async def _select(hass: HomeAssistant, option: str) -> None:
    await hass.services.async_call(
        SELECT_DOMAIN,
        SelectService.SELECT_OPTION,
        {TargetKey.ENTITY_ID: ENTITY_ID, SelectServiceArgument.OPTION: option},
        blocking=True,
    )


async def test_select_option(hass: HomeAssistant, mock_client: MagicMock) -> None:
    """Test the select shows the IAM-T1's interval and writes a new one."""
    await _setup_iam_t1(hass)
    state = hass.states.get(ENTITY_ID)
    assert state.state == "10"
    assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == OPTIONS

    await _select(hass, "5")

    assert mock_client.write_gatt_char.await_args.args[1] == _interval_frame(0x02)
    assert hass.states.get(ENTITY_ID).state == "5"


@pytest.mark.usefixtures("mock_client")
@pytest.mark.parametrize(
    ("target", "patched", "translation_key"),
    [
        (
            "homeassistant.components.inkbird.coordinator.async_ble_device_from_address",
            {"return_value": None},
            "not_connectable",
        ),
        (
            "inkbird_ble.parser.INKBIRDBluetoothDeviceData.async_set_sampling_interval",
            {"side_effect": BleakError("No confirmation")},
            "set_sampling_interval_failed",
        ),
    ],
)
async def test_select_option_error(
    hass: HomeAssistant, target: str, patched: dict[str, Any], translation_key: str
) -> None:
    """Test a failed write raises a translated error and keeps the value."""
    await _setup_iam_t1(hass)

    with patch(target, **patched), pytest.raises(HomeAssistantError) as exc_info:
        await _select(hass, "5")

    assert exc_info.value.translation_key == translation_key
    assert hass.states.get(ENTITY_ID).state == "10"


async def test_select_option_waits_for_poll(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test a write waits until a running poll has disconnected."""
    await _setup_iam_t1(hass)
    answer = mock_client.write_gatt_char.side_effect
    release = asyncio.Event()

    async def held_answer(*args: Any, **kwargs: Any) -> None:
        await release.wait()
        await answer(*args, **kwargs)

    mock_client.write_gatt_char.side_effect = held_answer
    mock_client.write_gatt_char.reset_mock()
    _advertise(hass, MONOTONIC_TIME() + 700)
    async_fire_time_changed(hass, dt_util.utcnow() + FALLBACK_POLL_INTERVAL)
    select = hass.async_create_task(_select(hass, "5"))
    for _ in range(10):
        await asyncio.sleep(0)
    try:
        assert mock_client.write_gatt_char.await_count == 1  # only the poll
    finally:
        release.set()
        await select

    written = [call.args[1] for call in mock_client.write_gatt_char.await_args_list]
    assert written == [REQUEST, REQUEST, _interval_frame(0x02)]


async def test_one_minute_interval_polls_every_minute(hass: HomeAssistant) -> None:
    """Test an IAM-T1 at a one minute interval is read every minute.

    It keeps sending the same, deduplicated advertisement, so the poll timer
    must use the time the manager last saw it.
    """
    client = _mock_client(interval_code=0x00)
    now = MONOTONIC_TIME()
    with (
        patch("inkbird_ble.parser.establish_connection", return_value=client),
        patch(
            "homeassistant.components.bluetooth.active_update_processor.monotonic_time_coarse",
            side_effect=lambda: now,
        ),
    ):
        await _setup_iam_t1(hass)
        assert hass.states.get(ENTITY_ID).state == "1"
        polls = client.disconnect.await_count

        for minute in range(1, 4):
            now += 60
            _advertise(hass, now)
            async_fire_time_changed(
                hass, dt_util.utcnow() + FALLBACK_POLL_INTERVAL * minute
            )
            await hass.async_block_till_done()
            assert client.disconnect.await_count == polls + minute


async def test_select_restored_after_restart(
    hass: HomeAssistant, mock_client: MagicMock
) -> None:
    """Test the select restores its value after a restart and still writes."""
    await _setup_iam_t1(hass)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await hass.async_stop()

    async with async_test_home_assistant() as test_hass:
        await async_setup_component(test_hass, BLUETOOTH_DOMAIN, {})
        MockConfigEntry(
            domain=DOMAIN,
            entry_id=entry.entry_id,
            unique_id=entry.unique_id,
            data=dict(entry.data),
        ).add_to_hass(test_hass)
        assert await test_hass.config_entries.async_setup(entry.entry_id)
        with patch("inkbird_ble.parser.establish_connection", side_effect=BleakError):
            _advertise(test_hass, MONOTONIC_TIME())
            await test_hass.async_block_till_done()
        state = test_hass.states.get(ENTITY_ID)
        assert state.state == "10"
        assert state.attributes[SelectEntityCapabilityAttribute.OPTIONS] == OPTIONS

        await _select(test_hass, "5")

        assert mock_client.write_gatt_char.await_args.args[1] == _interval_frame(0x02)
        assert test_hass.states.get(ENTITY_ID).state == "5"
        await test_hass.async_stop()


@pytest.mark.usefixtures("mock_client")
async def test_select_unavailable(hass: HomeAssistant) -> None:
    """Test the select is unavailable when the IAM-T1 is out of range."""
    await _setup_iam_t1(hass)

    with (
        patch_bluetooth_time(
            MONOTONIC_TIME() + FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1
        ),
        patch_all_discovered_devices([]),
    ):
        async_fire_time_changed(
            hass, dt_util.utcnow() + timedelta(seconds=UNAVAILABLE_TRACK_SECONDS)
        )
        await hass.async_block_till_done()

    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE
