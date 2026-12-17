"""Test the Melnor integration setup."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from syrupy.assertion import SnapshotAssertion

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothReachabilityIntent
from homeassistant.components.melnor.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .conftest import (
    FAKE_ADDRESS_1,
    mock_config_entry,
    patch_async_ble_device_from_address,
    patch_async_register_callback,
    patch_melnor_device,
)


async def test_device_registry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    snapshot: SnapshotAssertion,
) -> None:
    """Test the device registry entry, including the Bluetooth connection."""
    entry = mock_config_entry(hass)

    with (
        patch_async_ble_device_from_address(),
        patch_melnor_device(),
        patch_async_register_callback(),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, FAKE_ADDRESS_1), entry.entry_id
    )
    assert device_entry == snapshot


async def test_zone_device_via_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test that zone devices link to the parent device via via_device_id."""
    entry = mock_config_entry(hass)

    with (
        patch_async_ble_device_from_address(),
        patch_melnor_device(),
        patch_async_register_callback(),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)

    parent_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, FAKE_ADDRESS_1), entry.entry_id
    )
    zone_device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{FAKE_ADDRESS_1}-zone0"), entry.entry_id
    )

    assert parent_device is not None
    assert zone_device is not None
    assert zone_device.via_device_id == parent_device.id


async def test_setup_retries_when_device_not_found(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test setup retries with a diagnostic reason when the device is missing."""
    address = "aa:bb:cc:dd:ee:ff"
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_ADDRESS: address})
    entry.add_to_hass(hass)

    with (
        patch_async_ble_device_from_address(None) as mock_find_device,
        patch.object(
            bluetooth,
            "async_address_reachability_diagnostics",
            return_value="mock reachability reason",
        ) as mock_diagnostics,
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY
    mock_find_device.assert_called_once_with(hass, address)
    mock_diagnostics.assert_called_once_with(
        hass, address.upper(), BluetoothReachabilityIntent.CONNECTION
    )
    assert (
        "Couldn't find a nearby device for address: "
        f"{address}: mock reachability reason" in caplog.text
    )
