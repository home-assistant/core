"""Test the Keymitt MicroBot integration setup."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.bluetooth import BluetoothReachabilityIntent
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_ADDRESS
from homeassistant.core import HomeAssistant

from . import DOMAIN, ENTRY_CONFIG


async def test_setup_retries_when_device_not_found(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test setup is retried with a diagnostic reason when the device is missing."""
    address = ENTRY_CONFIG[CONF_ADDRESS]
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_CONFIG, CONF_ACCESS_TOKEN: "mock token"},
        unique_id=address,
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.keymitt_ble.bluetooth."
        "async_address_reachability_diagnostics",
        return_value="mock reachability reason",
    ) as mock_diagnostics:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    mock_diagnostics.assert_called_once_with(
        hass, address.upper(), BluetoothReachabilityIntent.CONNECTION
    )
    assert (
        f"Could not find MicroBot with address {address}: "
        "mock reachability reason" in caplog.text
    )
