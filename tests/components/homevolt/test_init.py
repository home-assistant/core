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
    clamp = "a46dd4fffee4c540"
    mock_homevolt_client.unique_id = mac
    mock_homevolt_client.device_metadata[clamp] = DeviceMetadata(
        name="Pulse Ct Grid Sensor", model="pulse_ct"
    )
    mock_homevolt_client.sensors["Power grid"] = Sensor(
        value=-3920, type="power", device_identifier=clamp
    )
    mock_config_entry.add_to_hass(hass)

    # Only a MAC based EMS device exists, so it is renamed in place.
    ems_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{mac}_ems_{mac}")},
    )
    # The serial based clamp device was kept next to the MAC based one.
    clamp_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{serial}_{clamp}")},
    )
    mac_clamp_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{mac}_{clamp}")},
    )
    switch = entity_registry.async_get_or_create(
        "switch",
        DOMAIN,
        f"{mac}_local_mode",
        config_entry=mock_config_entry,
        device_id=ems_device.id,
    )
    clamp_power = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{mac}_Power grid",
        config_entry=mock_config_entry,
        device_id=mac_clamp_device.id,
    )
    # The new id already exists, so the MAC based duplicate is left alone.
    existing = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{serial}_energy_imported",
        config_entry=mock_config_entry,
    )
    duplicate = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{mac}_energy_imported",
        config_entry=mock_config_entry,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert device_registry.async_get(ems_device.id).identifiers == {
        (DOMAIN, f"{serial}_ems_{serial}")
    }
    assert device_registry.async_get(clamp_device.id).identifiers == {
        (DOMAIN, f"{serial}_{clamp}")
    }

    switch_entry = entity_registry.async_get(switch.entity_id)
    assert switch_entry.unique_id == f"{serial}_local_mode"
    assert switch_entry.device_id == ems_device.id
    assert hass.states.get(switch.entity_id) is not None

    clamp_entry = entity_registry.async_get(clamp_power.entity_id)
    assert clamp_entry.unique_id == f"{serial}_Power grid"
    assert clamp_entry.device_id == clamp_device.id
    assert hass.states.get(clamp_power.entity_id).state == "-3920"

    assert (
        entity_registry.async_get(existing.entity_id).unique_id
        == f"{serial}_energy_imported"
    )
    assert (
        entity_registry.async_get(duplicate.entity_id).unique_id
        == f"{mac}_energy_imported"
    )

    # No replacement entities or devices were created with MAC based ids.
    assert not [
        entry
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entry.unique_id.startswith(mac) and entry.entity_id != duplicate.entity_id
    ]
    assert not [
        device
        for device in dr.async_entries_for_config_entry(
            device_registry, mock_config_entry.entry_id
        )
        if device.id != mac_clamp_device.id
        and any(identifier.startswith(mac) for _, identifier in device.identifiers)
    ]
