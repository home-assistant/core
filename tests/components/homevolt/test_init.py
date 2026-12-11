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


@pytest.mark.parametrize(
    ("clamp_function", "expected_state"), [("grid", "-3920"), ("solar", "0")]
)
async def test_migrate_ct_keys_to_function(
    hass: HomeAssistant,
    clamp_function: str,
    expected_state: str,
    mock_homevolt_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test CT sensor ids keyed by hardware type move to the function keys."""
    serial = mock_config_entry.unique_id
    grid, solar, load = "a46dd4fffee4c540", "3c2ef5fffe2fe561", "0000000000000000"
    mock_homevolt_client.device_metadata |= {
        grid: DeviceMetadata(name="Pulse Ct Grid Sensor", model="pulse_ct"),
        solar: DeviceMetadata(name="Pulse Ct Solar Sensor", model="pulse_ct"),
        load: DeviceMetadata(name="Virtual Load Sensor", model="virtual"),
    }
    mock_homevolt_client.sensors |= {
        "Power grid": Sensor(value=-3920, type="power", device_identifier=grid),
        "Power solar": Sensor(value=0, type="power", device_identifier=solar),
        "Power load": Sensor(value=500, type="power", device_identifier=load),
        "Energy imported solar": Sensor(
            value=1, type="energy_imported", device_identifier=solar
        ),
    }
    mock_config_entry.add_to_hass(hass)

    def add(device_identifier: str, unique_id: str) -> er.RegistryEntry:
        device = device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, f"{serial}_{device_identifier}")},
        )
        return entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            unique_id,
            config_entry=mock_config_entry,
            device_id=device.id,
        )

    clamp = {"grid": grid, "solar": solar}[clamp_function]
    clamp_power = add(clamp, f"{serial}_Power pulse_ct")
    load_power = add(load, f"{serial}_Power virtual")
    # Kept from older firmware, so the new id already exists and it stays.
    existing = add(solar, f"{serial}_Energy imported solar")
    duplicate = add(solar, f"{serial}_Energy imported pulse_ct")
    no_device = entity_registry.async_get_or_create(
        "sensor", DOMAIN, f"{serial}_RSSI pulse_ct", config_entry=mock_config_entry
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert {
        entity_id: entity_registry.async_get(entity_id).unique_id
        for entity_id in (
            clamp_power.entity_id,
            load_power.entity_id,
            existing.entity_id,
            duplicate.entity_id,
            no_device.entity_id,
        )
    } == {
        clamp_power.entity_id: f"{serial}_Power {clamp_function}",
        load_power.entity_id: f"{serial}_Power load",
        existing.entity_id: f"{serial}_Energy imported solar",
        duplicate.entity_id: f"{serial}_Energy imported pulse_ct",
        no_device.entity_id: f"{serial}_RSSI pulse_ct",
    }
    assert hass.states.get(clamp_power.entity_id).state == expected_state


async def test_migrate_ct_keys_with_stored_model(
    hass: HomeAssistant,
    mock_homevolt_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test the stored device model is used when the metadata is missing."""
    serial = mock_config_entry.unique_id
    grid = "a46dd4fffee4c540"
    mock_homevolt_client.sensors["Power grid"] = Sensor(
        value=-3920, type="power", device_identifier=grid
    )
    mock_config_entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{serial}_{grid}"), ("other", "kept")},
        model="pulse_ct",
    )
    entity = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{serial}_Power pulse_ct",
        config_entry=mock_config_entry,
        device_id=device.id,
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity.entity_id).unique_id == (
        f"{serial}_Power grid"
    )
    assert hass.states.get(entity.entity_id).state == "-3920"
