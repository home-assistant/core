"""Tests for init methods."""

from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.kulersky.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr


async def test_migrate_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test migrate config entry from v1 to v2."""

    mock_config_entry_v1 = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="KulerSky",
    )

    mock_config_entry_v1.add_to_hass(hass)

    # Create device registry entries for old integration
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry_v1.entry_id,
        identifiers={(DOMAIN, "AA:BB:CC:11:22:33")},
        name="KuLight 1",
    )
    device_registry.async_get_or_create(
        config_entry_id=mock_config_entry_v1.entry_id,
        identifiers={(DOMAIN, "AA:BB:CC:44:55:66")},
        name="KuLight 2",
    )
    await hass.config_entries.async_setup(mock_config_entry_v1.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry_v1.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry_v1.version == 2
    assert mock_config_entry_v1.unique_id == "AA:BB:CC:11:22:33"
    assert mock_config_entry_v1.data == {
        CONF_ADDRESS: "AA:BB:CC:11:22:33",
    }


async def test_migrate_entry_no_devices_found(
    hass: HomeAssistant,
) -> None:
    """Test migrate config entry from v1 to v2."""

    mock_config_entry_v1 = MockConfigEntry(
        version=1,
        domain=DOMAIN,
        title="KulerSky",
    )

    mock_config_entry_v1.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry_v1.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry_v1.state is ConfigEntryState.MIGRATION_ERROR
    assert (
        mock_config_entry_v1.reason
        == "Cannot migrate the configuration because no devices are registered"
    )
    assert mock_config_entry_v1.version == 1


async def test_setup_retries_when_device_not_found(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test setup is retried with a diagnostic reason when the device is missing."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ADDRESS: "aa:bb:cc:11:22:33"},
        unique_id="aa:bb:cc:11:22:33",
        version=2,
    )
    entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.kulersky.async_ble_device_from_address",
            return_value=None,
        ),
        patch(
            "homeassistant.components.kulersky.async_address_reachability_diagnostics",
            return_value="mock reachability reason",
        ) as mock_diagnostics,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_diagnostics.call_args.args[1] == "AA:BB:CC:11:22:33"
    assert (
        "Could not find Kuler Sky device with address aa:bb:cc:11:22:33: "
        "mock reachability reason" in caplog.text
    )
