"""Test the medcom_ble integration setup."""

from unittest.mock import MagicMock

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.bluetooth import BluetoothReachabilityIntent
from homeassistant.components.medcom_ble.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant


async def test_setup_retries_when_device_not_found(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    mock_ble_device_from_address: MagicMock,
    mock_reachability_diagnostics: MagicMock,
) -> None:
    """Test setup retries with a diagnostic reason when the device is missing."""
    address = "aa:bb:cc:dd:ee:ff"
    entry = MockConfigEntry(domain=DOMAIN, unique_id=address)
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    mock_ble_device_from_address.assert_called_once_with(hass, address)
    mock_reachability_diagnostics.assert_called_once_with(
        hass, address.upper(), BluetoothReachabilityIntent.CONNECTION
    )
    assert (
        "Could not find Medcom BLE device with address "
        f"{address}: mock reachability reason" in caplog.text
    )
