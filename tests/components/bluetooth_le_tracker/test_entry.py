"""Tests for config-entry based Bluetooth LE trackers."""

from datetime import timedelta
import time
from unittest.mock import AsyncMock, MagicMock, patch

from bleak import BleakError
from freezegun import freeze_time
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.components.bluetooth import (
    generate_advertisement_data,
    generate_ble_device,
    inject_bluetooth_service_info,
    patch_all_discovered_devices,
    patch_bluetooth_time,
)

from homeassistant.components.bluetooth import (
    FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS,
    BluetoothServiceInfoBleak,
)
from homeassistant.components.bluetooth_le_tracker.const import (
    CONF_TRACK_BATTERY,
    CONF_TRACK_BATTERY_INTERVAL,
    DOMAIN,
    SUBENTRY_DEVICE,
)
from homeassistant.components.device_tracker import CONF_SCAN_INTERVAL, CONF_TRACK_NEW
from homeassistant.const import STATE_HOME, STATE_NOT_HOME, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import ADDRESS, SERVICE_INFO

TRACKER = "device_tracker.test_device"
BATTERY = "sensor.test_device_battery"


async def test_present_at_startup(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A device already in range is home when the entry starts."""
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(TRACKER).state == STATE_HOME
    assert hass.states.get(BATTERY) is None


async def test_presence_and_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Track presence and clean up subscriptions on unload."""
    start = time.monotonic()
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(TRACKER).state == STATE_NOT_HOME
    assert entity_registry.async_get(TRACKER).unique_id == ADDRESS
    assert device_registry.async_get_device_by_connection(
        (dr.CONNECTION_BLUETOOTH, ADDRESS), mock_config_entry.entry_id
    )
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    await hass.async_block_till_done()
    assert hass.states.get(TRACKER).state == STATE_HOME
    offset = FALLBACK_MAXIMUM_STALE_ADVERTISEMENT_SECONDS + 1
    with patch_bluetooth_time(start + offset), patch_all_discovered_devices([]):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=offset))
        await hass.async_block_till_done()
    assert hass.states.get(TRACKER).state == STATE_NOT_HOME
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    assert hass.states.get(TRACKER).state == STATE_UNAVAILABLE


@pytest.mark.parametrize(
    ("reading", "expected"),
    [
        pytest.param(b"\x00", "0", id="empty-battery"),
        pytest.param(b"\x64", "100", id="full-battery"),
        pytest.param(b"\x65", "unavailable", id="invalid-battery"),
        pytest.param(BleakError("unavailable"), "unavailable", id="connection-error"),
    ],
)
async def test_battery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    reading: bytes | Exception,
    expected: str,
) -> None:
    """Battery reads handle valid values and connection errors."""
    mock_config_entry.add_to_hass(hass)
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            **subentry.data,
            CONF_TRACK_BATTERY: True,
            CONF_TRACK_BATTERY_INTERVAL: 1,
        },
    )
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.read_gatt_char = AsyncMock(side_effect=[reading])
    with patch(
        "homeassistant.components.bluetooth_le_tracker.sensor.BleakClient",
        return_value=client,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(BATTERY).state == expected
    client.read_gatt_char.assert_awaited_once()


async def test_battery_interval_and_reconfigure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Battery checks respect the interval and stop when disabled."""
    mock_config_entry.add_to_hass(hass)
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            **subentry.data,
            CONF_TRACK_BATTERY: True,
            CONF_TRACK_BATTERY_INTERVAL: 1,
        },
    )
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.read_gatt_char = AsyncMock(return_value=b"\x32")
    now = dt_util.utcnow()
    with (
        freeze_time(now) as frozen,
        patch(
            "homeassistant.components.bluetooth_le_tracker.sensor.BleakClient",
            return_value=client,
        ),
        patch(
            "homeassistant.components.bluetooth.async_ble_device_from_address",
            return_value=generate_ble_device(ADDRESS, None),
        ),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(BATTERY).state == "50"
        inject_bluetooth_service_info(hass, SERVICE_INFO)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert client.read_gatt_char.await_count == 1
        frozen.tick(timedelta(hours=1, seconds=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        assert client.read_gatt_char.await_count == 2
        result = await mock_config_entry.start_subentry_reconfigure_flow(
            hass, subentry.subentry_id
        )
        await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {CONF_TRACK_BATTERY: False, CONF_TRACK_BATTERY_INTERVAL: 1},
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(BATTERY) is None
        assert entity_registry.async_get(BATTERY) is None
        frozen.tick(timedelta(hours=1, seconds=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        assert client.read_gatt_char.await_count == 2


async def test_battery_reads_when_device_appears(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Read the battery once a previously absent device is connectable."""
    mock_config_entry.add_to_hass(hass)
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_TRACK_BATTERY: True},
    )
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.read_gatt_char = AsyncMock(return_value=b"\x32")
    with patch(
        "homeassistant.components.bluetooth_le_tracker.sensor.BleakClient",
        return_value=client,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(BATTERY).state == STATE_UNAVAILABLE
        client.read_gatt_char.assert_not_awaited()
        inject_bluetooth_service_info(hass, SERVICE_INFO)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(BATTERY).state == "50"
        client.read_gatt_char.assert_awaited_once()


async def test_automatic_discovery_disabled(hass: HomeAssistant) -> None:
    """Do not add nearby devices when automatic discovery is disabled."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={}, options={CONF_TRACK_NEW: False, CONF_SCAN_INTERVAL: 12}
    )
    entry.add_to_hass(hass)
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    assert await hass.config_entries.async_setup(entry.entry_id)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done()
    assert not entry.subentries


async def test_automatic_discovery(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Discover only after five distinct advertisements at the configured interval."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={}, options={CONF_TRACK_NEW: True, CONF_SCAN_INTERVAL: 30}
    )
    entry.add_to_hass(hass)
    info = BluetoothServiceInfoBleak(
        name="Test device",
        address=ADDRESS,
        rssi=-60,
        manufacturer_data={},
        service_data={},
        service_uuids=[],
        source="local",
        device=generate_ble_device(ADDRESS, None),
        advertisement=generate_advertisement_data(local_name="Test device"),
        time=1,
        connectable=False,
        tx_power=-127,
    )
    now = dt_util.utcnow()
    with (
        freeze_time(now) as frozen,
        patch(
            "homeassistant.components.bluetooth.async_discovered_service_info",
            return_value=[info],
        ) as discovered,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert discovered.call_count == 1
        frozen.tick(timedelta(seconds=29))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        assert discovered.call_count == 1
        for _ in range(5):
            frozen.tick(timedelta(seconds=31))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done()
        assert not entry.subentries
        for index in range(2, 6):
            info.time = index
            frozen.tick(timedelta(seconds=31))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done()
        assert len(entry.get_subentries_of_type(SUBENTRY_DEVICE)) == 1
        subentry = next(iter(entry.subentries.values()))
        assert entity_registry.async_get(TRACKER).unique_id == ADDRESS
        assert (
            entity_registry.async_get(TRACKER).config_subentry_id
            == subentry.subentry_id
        )
        assert hass.states.get(BATTERY) is None
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert len(entry.subentries) == 1
        assert entity_registry.async_get(TRACKER).unique_id == ADDRESS
