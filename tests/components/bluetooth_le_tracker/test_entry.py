"""Tests for config-entry based Bluetooth LE trackers."""

import asyncio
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
from homeassistant.components.bluetooth_le_tracker import DEFAULT_SCAN_INTERVAL
from homeassistant.components.bluetooth_le_tracker.const import (
    CONF_EXCLUDED_ADDRESSES,
    CONF_TRACK_BATTERY,
    DOMAIN,
    SUBENTRY_DEVICE,
)
from homeassistant.components.bluetooth_le_tracker.device_tracker import (
    DEFAULT_TRACK_BATTERY_INTERVAL,
)
from homeassistant.components.device_tracker.legacy import ATTR_BATTERY, CONF_TRACK_NEW
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import (
    CONF_ADDRESS,
    STATE_HOME,
    STATE_NOT_HOME,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .conftest import ADDRESS, SERVICE_INFO

TRACKER = "device_tracker.test_device"


async def test_present_at_startup(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """A device already in range is home when the entry starts."""
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(TRACKER).state == STATE_HOME


async def test_presence_and_unload(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Track presence and clean up subscriptions on unload."""
    start = time.monotonic()
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(TRACKER).state == STATE_NOT_HOME
    assert entity_registry.async_get(TRACKER).unique_id == ADDRESS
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


async def test_battery_attribute(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Expose a successful battery read on the tracker."""
    mock_config_entry.add_to_hass(hass)
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_TRACK_BATTERY: True},
    )
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.read_gatt_char = AsyncMock(return_value=b"\x32")
    with (
        patch(
            "homeassistant.components.bluetooth_le_tracker.device_tracker.BleakClient",
            return_value=client,
        ),
        patch(
            "homeassistant.components.bluetooth_le_tracker.device_tracker.async_call_later"
        ) as call_later,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert hass.states.get(TRACKER).attributes[ATTR_BATTERY] == 50
        client.read_gatt_char.assert_awaited_once()
        call_later.assert_called_once()
        call_hass, interval, timer_callback = call_later.call_args.args
        assert call_hass is hass
        assert interval == DEFAULT_TRACK_BATTERY_INTERVAL
        timer_callback(dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
        assert client.read_gatt_char.await_count == 2


@pytest.mark.parametrize(
    "reading",
    [
        pytest.param(BleakError("unavailable"), id="connection-error"),
        pytest.param(b"\x65", id="invalid-value"),
    ],
)
async def test_battery_attribute_read_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    reading: bytes | BleakError,
) -> None:
    """Omit the battery attribute when the read fails or is invalid."""
    mock_config_entry.add_to_hass(hass)
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_TRACK_BATTERY: True},
    )
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.read_gatt_char = AsyncMock(side_effect=[reading])
    with patch(
        "homeassistant.components.bluetooth_le_tracker.device_tracker.BleakClient",
        return_value=client,
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert ATTR_BATTERY not in hass.states.get(TRACKER).attributes


async def test_battery_read_cancelled_on_unload(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Cancel an in-flight battery read and its pending timer on unload."""
    mock_config_entry.add_to_hass(hass)
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={**subentry.data, CONF_TRACK_BATTERY: True},
    )
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    read_started = asyncio.Event()
    read_cancelled = asyncio.Event()

    async def _read_battery(*_args: object) -> bytes:
        read_started.set()
        try:
            await asyncio.Future[None]()
        except asyncio.CancelledError:
            read_cancelled.set()
            raise

    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.read_gatt_char = AsyncMock(side_effect=_read_battery)
    cancel_timer = MagicMock()
    with (
        patch(
            "homeassistant.components.bluetooth_le_tracker.device_tracker.BleakClient",
            return_value=client,
        ),
        patch(
            "homeassistant.components.bluetooth_le_tracker.device_tracker.async_call_later",
            return_value=cancel_timer,
        ),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        async with asyncio.timeout(1):
            await read_started.wait()
        assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
        async with asyncio.timeout(1):
            await read_cancelled.wait()

    cancel_timer.assert_called_once_with()


async def test_automatic_discovery_disabled(hass: HomeAssistant) -> None:
    """Do not add nearby devices when automatic discovery is disabled."""
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={CONF_TRACK_NEW: False})
    entry.add_to_hass(hass)
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    assert await hass.config_entries.async_setup(entry.entry_id)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
    await hass.async_block_till_done()
    assert not entry.subentries


async def test_automatic_discovery(
    hass: HomeAssistant, entity_registry: er.EntityRegistry
) -> None:
    """Discover only after five distinct advertisements at the fixed interval."""
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={CONF_TRACK_NEW: True})
    entry.add_to_hass(hass)
    info = BluetoothServiceInfoBleak(
        name="Test device",
        address=ADDRESS.lower(),
        rssi=-60,
        manufacturer_data={},
        service_data={},
        service_uuids=[],
        source="local",
        device=generate_ble_device(ADDRESS.lower(), None),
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
        frozen.tick(timedelta(seconds=DEFAULT_SCAN_INTERVAL - 1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        assert discovered.call_count == 1
        for _ in range(5):
            frozen.tick(timedelta(seconds=DEFAULT_SCAN_INTERVAL + 1))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done()
        assert not entry.subentries
        for index in range(2, 6):
            info.time = index
            frozen.tick(timedelta(seconds=DEFAULT_SCAN_INTERVAL + 1))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done()
        assert len(entry.get_subentries_of_type(SUBENTRY_DEVICE)) == 1
        subentry = next(iter(entry.subentries.values()))
        assert subentry.unique_id == ADDRESS
        assert subentry.data[CONF_ADDRESS] == ADDRESS.lower()
        assert entity_registry.async_get(TRACKER).unique_id == ADDRESS
        assert (
            entity_registry.async_get(TRACKER).config_subentry_id
            == subentry.subentry_id
        )
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        assert len(entry.subentries) == 1
        assert entity_registry.async_get(TRACKER).unique_id == ADDRESS


async def test_automatic_discovery_exclusion(hass: HomeAssistant) -> None:
    """Persist a removed device as an automatic discovery exclusion."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={CONF_TRACK_NEW: True},
        subentries_data=[
            {
                "subentry_type": SUBENTRY_DEVICE,
                "title": "Test device",
                "unique_id": ADDRESS,
                "data": {CONF_ADDRESS: ADDRESS, CONF_TRACK_BATTERY: False},
            }
        ],
    )
    entry.add_to_hass(hass)
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    with patch(
        "homeassistant.components.bluetooth.async_discovered_service_info",
        return_value=[SERVICE_INFO],
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        subentry = next(iter(entry.subentries.values()))
        assert hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
        await hass.async_block_till_done()
        assert entry.options[CONF_EXCLUDED_ADDRESSES] == [ADDRESS]
        assert not entry.subentries
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
        await hass.async_block_till_done()
        assert not entry.subentries

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS.lower()}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_EXCLUDED_ADDRESSES] == []
    assert next(iter(entry.subentries.values())).unique_id == ADDRESS
