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
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.homevolt.const import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.setup import async_setup_component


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
    area_registry: ar.AreaRegistry,
    label_registry: lr.LabelRegistry,
) -> None:
    """Test ids created from a MAC based ecu_id move back to the serial."""
    garage = area_registry.async_create("Garage")
    old_label = label_registry.async_create("Old")
    new_label = label_registry.async_create("New")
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
        identifiers={(DOMAIN, f"{mac}_ems_{mac}"), ("other", "kept")},
    )
    # The serial based clamp device was kept next to the MAC based one.
    clamp_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{serial}_{clamp}")},
    )
    device_registry.async_update_device(
        clamp_device.id,
        disabled_by=dr.DeviceEntryDisabler.USER,
        labels={old_label.label_id},
    )
    mac_clamp_device = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"{mac}_{clamp}")},
    )
    device_registry.async_update_device(
        mac_clamp_device.id, area_id=garage.id, labels={new_label.label_id}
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
    # A disabled serial entity is kept as is, the MAC based one is not moved.
    disabled_serial = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{serial}_energy_exported",
        config_entry=mock_config_entry,
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    active_mac = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{mac}_energy_exported",
        config_entry=mock_config_entry,
    )

    unrelated = entity_registry.async_get_or_create(
        "sensor", DOMAIN, "unrelated", config_entry=mock_config_entry
    )

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get(unrelated.entity_id).unique_id == "unrelated"

    assert device_registry.async_get(ems_device.id).identifiers == {
        (DOMAIN, f"{serial}_ems_{serial}"),
        ("other", "kept"),
    }
    clamp_device = device_registry.async_get(clamp_device.id)
    assert clamp_device.identifiers == {(DOMAIN, f"{serial}_{clamp}")}
    assert clamp_device.disabled_by is None
    assert clamp_device.area_id == garage.id
    assert clamp_device.labels == {old_label.label_id, new_label.label_id}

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

    disabled_entry = entity_registry.async_get(disabled_serial.entity_id)
    assert disabled_entry.unique_id == f"{serial}_energy_exported"
    assert disabled_entry.disabled
    assert (
        entity_registry.async_get(active_mac.entity_id).unique_id
        == f"{mac}_energy_exported"
    )

    # No replacement entities or devices were created with MAC based ids.
    assert {
        entry.unique_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entry.unique_id.startswith(mac)
    } == {f"{mac}_energy_imported", f"{mac}_energy_exported"}
    # The MAC based duplicate device is removed once its settings moved over.
    assert device_registry.async_get(mac_clamp_device.id) is None
    assert not {
        identifier
        for device in dr.async_entries_for_config_entry(
            device_registry, mock_config_entry.entry_id
        )
        for _, identifier in device.identifiers
        if identifier.startswith(mac)
    }

    # Later user changes survive a reload.
    device_registry.async_update_device(clamp_device.id, area_id=None, labels=set())
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    clamp_device = device_registry.async_get(clamp_device.id)
    assert clamp_device.area_id is None
    assert clamp_device.labels == set()


async def test_migration_skipped_without_entry_unique_id(
    hass: HomeAssistant,
    mock_homevolt_client: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test nothing is migrated when the entry has no unique_id."""
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: "127.0.0.1", CONF_PASSWORD: "test"}
    )
    entry.add_to_hass(hass)
    mock_homevolt_client.unique_id = "68b6b34d3084"
    old = entity_registry.async_get_or_create(
        "switch", DOMAIN, "68b6b34d3084_local_mode", config_entry=entry
    )

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entity_registry.async_get(old.entity_id).unique_id == (
        "68b6b34d3084_local_mode"
    )


async def test_remove_stale_device(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_homevolt_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test only devices with an old identifier can be removed."""
    assert await async_setup_component(hass, "config", {})
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    serial = mock_config_entry.unique_id
    stale = device_registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, "68b6b34d3084_ems_68b6b34d3084")},
    )
    current = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{serial}_ems_{serial}"), mock_config_entry.entry_id
    )
    assert current is not None

    client = await hass_ws_client(hass)
    response = await client.remove_device(current.id)
    assert not response["success"]
    response = await client.remove_device(stale.id)
    assert response["success"]
    assert device_registry.async_get(stale.id) is None


async def test_remove_device_without_entry_unique_id(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    mock_homevolt_client: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test devices can not be removed when the entry has no unique_id."""
    assert await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: "127.0.0.1", CONF_PASSWORD: "test"}
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    device = dr.async_entries_for_config_entry(device_registry, entry.entry_id)[0]

    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    assert not response["success"]
