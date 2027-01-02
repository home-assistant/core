"""Tests for the Bluetooth LE Tracker config flow."""

from types import MappingProxyType
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info

from homeassistant.components.bluetooth_le_tracker.const import (
    BATTERY_SERVICE_UUID,
    CONF_TRACK_BATTERY,
    DOMAIN,
    SUBENTRY_DEVICE,
)
from homeassistant.components.device_tracker.legacy import CONF_TRACK_NEW
from homeassistant.config_entries import SOURCE_USER, ConfigSubentry
from homeassistant.const import CONF_ADDRESS, STATE_HOME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.bluetooth import BluetoothServiceInfo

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
            result["flow_id"], {CONF_TRACK_NEW: True}
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {CONF_TRACK_NEW: True}
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def test_add_device(hass: HomeAssistant) -> None:
    """Add a discovered device using the scanner address for Bluetooth lookups."""
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={CONF_TRACK_NEW: False})
    entry.add_to_hass(hass)
    address = ADDRESS.lower()
    inject_bluetooth_service_info(
        hass,
        BluetoothServiceInfo(
            name="Test device",
            address=address,
            rssi=-60,
            manufacturer_data={},
            service_data={},
            service_uuids=[],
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
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["unique_id"] == ADDRESS
    assert result["title"] == "Test device"
    await hass.async_block_till_done()
    subentry = next(iter(entry.subentries.values()))
    assert subentry.data == {CONF_ADDRESS: address, CONF_TRACK_BATTERY: False}
    assert hass.states.get("device_tracker.test_device").state == STATE_HOME


async def test_add_device_without_advertisement(hass: HomeAssistant) -> None:
    """Add a device that has not been seen."""
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={CONF_TRACK_NEW: False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert next(iter(entry.subentries.values())).data == {
        CONF_ADDRESS: ADDRESS,
        CONF_TRACK_BATTERY: False,
    }


async def test_add_device_with_battery(hass: HomeAssistant) -> None:
    """Offer battery tracking for a device advertising the battery service."""
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={CONF_TRACK_NEW: False})
    entry.add_to_hass(hass)
    inject_bluetooth_service_info(
        hass,
        BluetoothServiceInfo(
            name="Test device",
            address=ADDRESS,
            rssi=-60,
            manufacturer_data={},
            service_data={},
            service_uuids=[str(BATTERY_SERVICE_UUID)],
            source="local",
        ),
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["step_id"] == "battery"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_BATTERY: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert next(iter(entry.subentries.values())).data == {
        CONF_ADDRESS: ADDRESS,
        CONF_TRACK_BATTERY: True,
    }


async def test_add_device_duplicate_while_configuring(hass: HomeAssistant) -> None:
    """Abort if the device is added while battery tracking is being configured."""
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={CONF_TRACK_NEW: False})
    entry.add_to_hass(hass)
    inject_bluetooth_service_info(
        hass,
        BluetoothServiceInfo(
            name="Test device",
            address=ADDRESS,
            rssi=-60,
            manufacturer_data={},
            service_data={},
            service_uuids=[str(BATTERY_SERVICE_UUID)],
            source="local",
        ),
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DEVICE), context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["step_id"] == "battery"
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            subentry_type=SUBENTRY_DEVICE,
            unique_id=ADDRESS,
            title="Test device",
            data=MappingProxyType({CONF_ADDRESS: ADDRESS, CONF_TRACK_BATTERY: False}),
        ),
    )
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_BATTERY: True}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("service_uuids", "step_id"),
    [
        pytest.param([], "reconfigure_unadvertised", id="unadvertised"),
        pytest.param(
            [str(BATTERY_SERVICE_UUID)], "reconfigure", id="advertises-battery"
        ),
    ],
)
async def test_reconfigure_battery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    service_uuids: list[str],
    step_id: str,
) -> None:
    """Update battery tracking for an existing device."""
    mock_config_entry.add_to_hass(hass)
    inject_bluetooth_service_info(
        hass,
        BluetoothServiceInfo(
            name="Test device",
            address=ADDRESS,
            rssi=-60,
            manufacturer_data={},
            service_data={},
            service_uuids=service_uuids,
            source="local",
        ),
    )
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    subentry = next(iter(mock_config_entry.subentries.values()))
    result = await mock_config_entry.start_subentry_reconfigure_flow(
        hass, subentry.subentry_id
    )
    assert result["step_id"] == step_id
    await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_TRACK_BATTERY: True}
    )
    assert subentry.data[CONF_TRACK_BATTERY] is True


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


async def test_scanner_options(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Update shared scanner options."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_TRACK_NEW: True}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_config_entry.options == {CONF_TRACK_NEW: True}
