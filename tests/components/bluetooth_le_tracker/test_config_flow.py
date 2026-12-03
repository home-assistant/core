"""Tests for the Bluetooth LE Tracker config flow."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info

from homeassistant.components.bluetooth_le_tracker.const import (
    BATTERY_SERVICE_UUID,
    CONF_TRACK_BATTERY,
    CONF_TRACK_BATTERY_INTERVAL,
    DOMAIN,
    SUBENTRY_DEVICE,
)
from homeassistant.components.device_tracker import CONF_SCAN_INTERVAL, CONF_TRACK_NEW
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.bluetooth import BluetoothServiceInfo
from homeassistant.helpers.translation import async_get_translations

from .conftest import ADDRESS, SERVICE_INFO


async def test_scanner_flow(hass: HomeAssistant) -> None:
    """Configure one scanner and reject a second."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    with patch(
        "homeassistant.components.bluetooth_le_tracker.async_setup_entry",
        return_value=None,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_TRACK_NEW: True, CONF_SCAN_INTERVAL: 30}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {CONF_TRACK_NEW: True, CONF_SCAN_INTERVAL: 30}
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


@pytest.mark.parametrize(
    ("service_uuids", "service_data"),
    [
        pytest.param([str(BATTERY_SERVICE_UUID).upper()], {}, id="service-uuid"),
        pytest.param([], {str(BATTERY_SERVICE_UUID): b"\x32"}, id="service-data"),
    ],
)
async def test_add_device_with_battery(
    hass: HomeAssistant, service_uuids: list[str], service_data: dict[str, bytes]
) -> None:
    """Offer battery tracking for an advertised battery service."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={}, options={CONF_TRACK_NEW: False, CONF_SCAN_INTERVAL: 12}
    )
    entry.add_to_hass(hass)
    inject_bluetooth_service_info(
        hass,
        BluetoothServiceInfo(
            name="Test device",
            address=ADDRESS,
            rssi=-60,
            manufacturer_data={},
            service_data=service_data,
            service_uuids=service_uuids,
            source="local",
        ),
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ADDRESS: "aa-bb-cc-dd-ee-ff"}
    )
    assert result["step_id"] == "battery"
    interval = next(
        key
        for key in result["data_schema"].schema
        if key == CONF_TRACK_BATTERY_INTERVAL
    )
    assert interval.visible == {"field": CONF_TRACK_BATTERY, "value": True}
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.read_gatt_char = AsyncMock(return_value=b"\x32")
    with patch(
        "homeassistant.components.bluetooth_le_tracker.sensor.BleakClient",
        return_value=client,
    ):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"],
            {CONF_TRACK_BATTERY: True, CONF_TRACK_BATTERY_INTERVAL: 6},
        )
        await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == ADDRESS
    assert result["title"] == "Test device"
    subentry = next(iter(entry.subentries.values()))
    assert subentry.data[CONF_TRACK_BATTERY_INTERVAL] == 6
    assert subentry.data[CONF_ADDRESS] == ADDRESS


async def test_add_device_without_battery(
    hass: HomeAssistant,
) -> None:
    """Skip battery configuration when the service is not advertised."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={}, options={CONF_TRACK_NEW: False, CONF_SCAN_INTERVAL: 12}
    )
    entry.add_to_hass(hass)
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    subentry = next(iter(entry.subentries.values()))
    assert subentry.data[CONF_TRACK_BATTERY] is False
    assert subentry.data[CONF_TRACK_BATTERY_INTERVAL] == 24


async def test_add_device_without_advertisement(hass: HomeAssistant) -> None:
    """Skip battery configuration when the device has not been seen."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={}, options={CONF_TRACK_NEW: False, CONF_SCAN_INTERVAL: 12}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert next(iter(entry.subentries.values())).data[CONF_TRACK_BATTERY] is False


async def test_invalid_address(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Reject invalid addresses and duplicate devices."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ADDRESS: "invalid"},
    )
    assert result["errors"] == {CONF_ADDRESS: "invalid_address"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ADDRESS: "aa-bb-cc-dd-ee-11"},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_duplicate_device(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Reject duplicate device addresses."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {CONF_ADDRESS: "aa-bb-cc-dd-ee-ff"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_device_list_excludes_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Show discovered devices that are not already tracked."""
    mock_config_entry.add_to_hass(hass)
    inject_bluetooth_service_info(hass, SERVICE_INFO)
    inject_bluetooth_service_info(
        hass,
        BluetoothServiceInfo(
            name="Other device",
            address="AA:BB:CC:DD:EE:11",
            rssi=-60,
            manufacturer_data={},
            service_data={},
            service_uuids=[],
            source="local",
        ),
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )
    assert result["data_schema"].schema[CONF_ADDRESS].config["options"] == [
        {"value": "AA:BB:CC:DD:EE:11", "label": "Other device (AA:BB:CC:DD:EE:11)"}
    ]


async def test_reconfigure_unavailable_preserves_battery(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Do not disable existing battery tracking when the device is unavailable."""
    mock_config_entry.add_to_hass(hass)
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            **subentry.data,
            CONF_TRACK_BATTERY: True,
            CONF_TRACK_BATTERY_INTERVAL: 6,
        },
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_DEVICE),
        context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry.subentry_id},
    )
    assert result["step_id"] == "reconfigure_unadvertised"
    translations = await async_get_translations(
        hass, "en", "config_subentries", {DOMAIN}
    )
    assert translations[
        "component.bluetooth_le_tracker.config_subentries.device.step.reconfigure_unadvertised.description"
    ]
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_BATTERY: True, CONF_TRACK_BATTERY_INTERVAL: 6}
    )
    assert result["type"] is FlowResultType.ABORT
    assert subentry.data[CONF_TRACK_BATTERY] is True
    assert subentry.data[CONF_TRACK_BATTERY_INTERVAL] == 6


@pytest.mark.parametrize(
    "advertisement",
    [
        pytest.param(None, id="not-seen"),
        pytest.param(SERVICE_INFO, id="no-battery-service"),
    ],
)
async def test_reconfigure_battery_not_advertised(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    advertisement: BluetoothServiceInfo | None,
) -> None:
    """Allow enabling battery tracking without a battery service advertisement."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    subentry = next(iter(mock_config_entry.subentries.values()))
    with patch(
        "homeassistant.components.bluetooth.async_last_service_info",
        return_value=advertisement,
    ):
        result = await hass.config_entries.subentries.async_init(
            (mock_config_entry.entry_id, SUBENTRY_DEVICE),
            context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry.subentry_id},
        )
    assert result["step_id"] == "reconfigure_unadvertised"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_BATTERY: True, CONF_TRACK_BATTERY_INTERVAL: 6}
    )
    assert result["type"] is FlowResultType.ABORT
    assert subentry.data[CONF_TRACK_BATTERY] is True


async def test_reconfigure_disable_battery_preserves_interval(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Hide the interval when disabled and retain it for the next configuration."""
    mock_config_entry.add_to_hass(hass)
    subentry = next(iter(mock_config_entry.subentries.values()))
    hass.config_entries.async_update_subentry(
        mock_config_entry,
        subentry,
        data={
            **subentry.data,
            CONF_TRACK_BATTERY: True,
            CONF_TRACK_BATTERY_INTERVAL: 6,
        },
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_DEVICE),
        context={"source": SOURCE_RECONFIGURE, "subentry_id": subentry.subentry_id},
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_BATTERY: False, CONF_TRACK_BATTERY_INTERVAL: 12}
    )
    assert result["type"] is FlowResultType.ABORT
    assert subentry.data[CONF_TRACK_BATTERY] is False
    assert subentry.data[CONF_TRACK_BATTERY_INTERVAL] == 6


async def test_scanner_options(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Update shared scanner options."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_TRACK_NEW: True, CONF_SCAN_INTERVAL: 60}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_TRACK_NEW: True, CONF_SCAN_INTERVAL: 60}
