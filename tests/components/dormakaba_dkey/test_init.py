"""Test the Dormakaba dKey integration setup."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.bluetooth import BluetoothReachabilityIntent
from homeassistant.components.dormakaba_dkey.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

from . import DKEY_DISCOVERY_INFO


async def test_setup_retries_when_device_not_found(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test setup is retried with a diagnostic reason when the device is missing."""
    address = DKEY_DISCOVERY_INFO.address.lower()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ADDRESS: address},
        unique_id=address,
    )
    entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.dormakaba_dkey.bluetooth."
        "async_address_reachability_diagnostics",
        return_value="mock reachability reason",
    ) as mock_diagnostics:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    mock_diagnostics.assert_called_once_with(
        hass, DKEY_DISCOVERY_INFO.address, BluetoothReachabilityIntent.CONNECTION
    )
    assert (
        f"Could not find dKey device with address {address}: "
        "mock reachability reason" in caplog.text
    )
