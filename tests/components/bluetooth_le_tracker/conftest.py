"""Session fixtures."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.bluetooth_le_tracker.const import (
    CONF_TRACK_BATTERY,
    CONF_TRACK_BATTERY_INTERVAL,
    DOMAIN,
    SUBENTRY_DEVICE,
)
from homeassistant.components.device_tracker import CONF_SCAN_INTERVAL, CONF_TRACK_NEW
from homeassistant.const import CONF_ADDRESS
from homeassistant.helpers.service_info.bluetooth import BluetoothServiceInfo

ADDRESS = "AA:BB:CC:DD:EE:FF"
SERVICE_INFO = BluetoothServiceInfo(
    name="Test device",
    address=ADDRESS,
    rssi=-60,
    manufacturer_data={},
    service_data={},
    service_uuids=[],
    source="local",
)


@pytest.fixture(autouse=True)
def mock_bluetooth(enable_bluetooth: None) -> None:
    """Auto mock bluetooth."""


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Create a tracker config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Bluetooth LE Tracker",
        data={},
        options={CONF_TRACK_NEW: False, CONF_SCAN_INTERVAL: 12},
        subentries_data=[
            {
                "subentry_type": SUBENTRY_DEVICE,
                "title": "Test device",
                "unique_id": ADDRESS,
                "data": {
                    CONF_ADDRESS: ADDRESS,
                    CONF_TRACK_BATTERY: False,
                    CONF_TRACK_BATTERY_INTERVAL: 24,
                },
            }
        ],
    )
