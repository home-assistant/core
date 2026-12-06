"""Test the Homevolt init module."""

from unittest.mock import MagicMock

from homevolt import (
    DeviceMetadata,
    HomevoltAuthenticationError,
    HomevoltConnectionError,
    HomevoltError,
    Sensor,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.homevolt.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


async def test_load_unload_entry(
    hass: HomeAssistant,
    mock_homevolt_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test load and unload entry."""
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_homevolt_client.close_connection.assert_called_once()


@pytest.mark.parametrize(
    ("side_effect", "expected_state"),
    [
        (
            HomevoltConnectionError("Connection failed"),
            ConfigEntryState.SETUP_RETRY,
        ),
        (
            HomevoltAuthenticationError("Authentication failed"),
            ConfigEntryState.SETUP_ERROR,
        ),
    ],
)
async def test_config_entry_setup_failure(
    hass: HomeAssistant,
    mock_homevolt_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    side_effect: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test the Homevolt configuration entry setup failures."""
    mock_homevolt_client.update_info.side_effect = side_effect
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is expected_state


@pytest.mark.parametrize(
    "exception",
    [
        pytest.param(HomevoltConnectionError("Connection failed"), id="connection"),
        pytest.param(HomevoltError("Connection failed"), id="homevolt"),
    ],
)
async def test_setup_retry_error_is_translated(
    hass: HomeAssistant,
    mock_homevolt_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    exception: HomevoltError,
) -> None:
    """Test communication errors expose translated setup retry reasons."""
    mock_homevolt_client.update_info.side_effect = exception
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_domain == DOMAIN
    assert mock_config_entry.error_reason_translation_key == "communication_error"
    assert mock_config_entry.error_reason_translation_placeholders == {
        "error": "Connection failed"
    }


async def test_migrate_mac_based_ids(
    hass: HomeAssistant,
    mock_homevolt_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test ids created from a MAC based ecu_id move back to the serial."""
    serial = mock_config_entry.unique_id
    mac = "68b6b34d3084"
    grid, solar = "a46dd4fffee4c540", "3c2ef5fffe2fe561"
    mock_homevolt_client.unique_id = mac
    mock_homevolt_client.device_metadata |= {
        grid: DeviceMetadata(name="Pulse Ct Grid Sensor", model="pulse_ct"),
        solar: DeviceMetadata(name="Pulse Ct Solar Sensor", model="pulse_ct"),
    }
    mock_homevolt_client.sensors |= {
        "Power grid": Sensor(value=-3920, type="power", device_identifier=grid),
        "Power solar": Sensor(value=0, type="power", device_identifier=solar),
        "Energy imported solar": Sensor(
            value=1, type="energy_imported", device_identifier=solar
        ),
    }
    mock_config_entry.add_to_hass(hass)

    ems_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{mac}_ems_{mac}")},
    )
    solar_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{mac}_{solar}")},
    )
    switch = entity_registry.async_get_or_create(
        "switch",
        DOMAIN,
        f"{mac}_local_mode",
        config_entry=mock_config_entry,
        device_id=ems_device.id,
    )
    solar_power = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{mac}_Power pulse_ct",
        config_entry=mock_config_entry,
        device_id=solar_device.id,
    )
    # Kept from before the firmware update, so it must stay as it is.
    grid_power = entity_registry.async_get_or_create(
        "sensor", DOMAIN, f"{serial}_Power grid", config_entry=mock_config_entry
    )
    # The new id already exists, so this one is left alone.
    existing = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{serial}_Energy imported solar",
        config_entry=mock_config_entry,
    )
    duplicate = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{mac}_Energy imported pulse_ct",
        config_entry=mock_config_entry,
        device_id=solar_device.id,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert device_registry.async_get(ems_device.id).identifiers == {
        (DOMAIN, f"{serial}_ems_{serial}")
    }
    assert device_registry.async_get(solar_device.id).identifiers == {
        (DOMAIN, f"{serial}_{solar}")
    }
    assert (
        entity_registry.async_get(switch.entity_id).unique_id == f"{serial}_local_mode"
    )
    assert (
        entity_registry.async_get(solar_power.entity_id).unique_id
        == f"{serial}_Power solar"
    )
    assert (
        entity_registry.async_get(grid_power.entity_id).unique_id
        == f"{serial}_Power grid"
    )
    assert (
        entity_registry.async_get(existing.entity_id).unique_id
        == f"{serial}_Energy imported solar"
    )
    assert (
        entity_registry.async_get(duplicate.entity_id).unique_id
        == f"{mac}_Energy imported pulse_ct"
    )
    assert (
        entity_registry.async_get_entity_id("sensor", DOMAIN, f"{serial}_Power grid")
        == grid_power.entity_id
    )
