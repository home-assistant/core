"""The tests for the opnsense device tracker platform."""

from datetime import timedelta
from unittest import mock

from aiopnsense import OPNsenseConnectionError
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.components import device_tracker
from homeassistant.components.opnsense.const import DOMAIN
from homeassistant.components.opnsense.device_tracker import OPNsenseDeviceTrackerEntity
from homeassistant.const import (
    STATE_HOME,
    STATE_NOT_HOME,
    STATE_UNAVAILABLE,
    EntityStateAttribute,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC

from .const import ARP


@pytest.mark.usefixtures("mock_opnsense_client")
async def test_device_tracker_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test device tracker platform setup."""

    # Setup the integration
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Check that device tracker entities are created
    device_tracker_entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    device_tracker_entities = [
        entity
        for entity in device_tracker_entities
        if entity.domain == device_tracker.DOMAIN
    ]

    # Should have 2 devices from ARP table
    assert len(device_tracker_entities) == 2

    # Check the unique IDs are correct
    entity_unique_ids = {entity.unique_id for entity in device_tracker_entities}
    assert "ff:ff:ff:ff:ff:ff" in entity_unique_ids
    assert "ff:ff:ff:ff:ff:fe" in entity_unique_ids

    # Entity IDs should follow default object-id generation
    entity_ids = {entity.entity_id for entity in device_tracker_entities}
    assert "device_tracker.ff_ff_ff_ff_ff_ff" in entity_ids
    assert "device_tracker.desktop" in entity_ids

    for mac_address in ("ff:ff:ff:ff:ff:ff", "ff:ff:ff:ff:ff:fe"):
        tracker_entity = next(
            entity
            for entity in device_tracker_entities
            if entity.unique_id == mac_address
        )
        device = device_registry.async_get_device_by_connection(
            (CONNECTION_NETWORK_MAC, mac_address), mock_config_entry.entry_id
        )
        assert device is not None
        assert tracker_entity.device_id == device.id
        assert tracker_entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION


@pytest.mark.usefixtures("mock_opnsense_client")
async def test_device_tracker_states(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test device tracker entity states and attributes."""
    # Setup the integration
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device_tracker_entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    device_tracker_entities = [
        entity
        for entity in device_tracker_entities
        if entity.domain == device_tracker.DOMAIN
    ]
    entity_ids_by_unique_id = {
        entity.unique_id: entity.entity_id for entity in device_tracker_entities
    }

    # Enable entities (device trackers are disabled by default)
    entity_registry.async_update_entity(
        entity_ids_by_unique_id["ff:ff:ff:ff:ff:ff"], disabled_by=None
    )
    entity_registry.async_update_entity(
        entity_ids_by_unique_id["ff:ff:ff:ff:ff:fe"], disabled_by=None
    )

    # Reload the config entry to activate the enabled entities
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Test first device (no hostname)
    entity_id_1 = entity_ids_by_unique_id["ff:ff:ff:ff:ff:ff"]
    state_1 = hass.states.get(entity_id_1)
    assert state_1 is not None
    assert state_1.state == "home"  # Should be connected since it's in ARP table
    assert state_1.attributes.get("ip") == "192.168.0.123"
    assert state_1.attributes.get("mac") == "ff:ff:ff:ff:ff:ff"

    # Test second device (with hostname and manufacturer)
    entity_id_2 = entity_ids_by_unique_id["ff:ff:ff:ff:ff:fe"]
    state_2 = hass.states.get(entity_id_2)
    assert state_2 is not None
    assert state_2.state == "home"  # Should be connected since it's in ARP table
    assert state_2.attributes.get("ip") == "192.168.0.167"
    assert state_2.attributes.get("mac") == "ff:ff:ff:ff:ff:fe"


async def test_device_tracker_with_interfaces_filter(
    hass: HomeAssistant,
    mock_opnsense_client: mock.AsyncMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Test device tracker with interface filtering."""
    # Create config entry with interface filtering
    mock_config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "url": "http://router.lan/api",
            "api_key": "key",
            "api_secret": "secret",
            "verify_ssl": False,
            "tracker_interfaces": ["WAN"],  # Filter to only WAN interface
        },
    )
    mock_config_entry.add_to_hass(hass)

    # Setup the integration
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # Check that no device tracker entities are created (since all devices are on LAN)
    device_tracker_entities = er.async_entries_for_config_entry(
        entity_registry, mock_config_entry.entry_id
    )
    device_tracker_entities = [
        entity
        for entity in device_tracker_entities
        if entity.domain == device_tracker.DOMAIN
    ]

    assert len(device_tracker_entities) == 0


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_device_tracker_coordinator_update_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opnsense_client: mock.AsyncMock,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test coordinator wraps client errors as UpdateFailed."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    tracked_entity = next(
        entity
        for entity in er.async_entries_for_config_entry(
            entity_registry, mock_config_entry.entry_id
        )
        if entity.domain == device_tracker.DOMAIN
        and entity.unique_id == "ff:ff:ff:ff:ff:fe"
    )

    assert hass.states.get(tracked_entity.entity_id).state != STATE_UNAVAILABLE

    mock_opnsense_client.get_arp_table.side_effect = OPNsenseConnectionError(
        "connection failed"
    )

    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert hass.states.get(tracked_entity.entity_id).state == STATE_UNAVAILABLE

    assert mock_opnsense_client.get_arp_table.call_count == 2


@pytest.mark.usefixtures("mock_opnsense_client")
async def test_device_tracker_missing_device_data_and_empty_ip(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opnsense_client: mock.AsyncMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test tracker property fallbacks for missing device and empty IP."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    coordinator = mock_config_entry.runtime_data.coordinator

    missing_entity = OPNsenseDeviceTrackerEntity(coordinator, "00:00:00:00:00:00")
    assert missing_entity.device_data is None

    mock_opnsense_client.get_arp_table.return_value = [
        {
            "expires": "2026-06-01T10:00:00+00:00",
            "hostname": "Desktop",
            "intf": "igb1",
            "intf_description": "LAN",
            "ip": "",
            "mac": "ff:ff:ff:ff:ff:fe",
            "manufacturer": "OEM",
        }
    ]
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    empty_ip_entity = OPNsenseDeviceTrackerEntity(coordinator, "ff:ff:ff:ff:ff:fe")
    assert empty_ip_entity.ip_address is None


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_device_tracker_device_names(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opnsense_client: mock.AsyncMock,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test the hostname names the device, and hostname changes rename it."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    # A client without a hostname names its device by its MAC address
    no_hostname_entity_id = "device_tracker.ff_ff_ff_ff_ff_ff"
    hostname_entity_id = "device_tracker.desktop"
    no_hostname_entry = entity_registry.async_get(no_hostname_entity_id)
    hostname_entry = entity_registry.async_get(hostname_entity_id)
    assert no_hostname_entry is not None
    assert hostname_entry is not None
    assert hostname_entry.original_name is None
    no_hostname_device = device_registry.async_get(no_hostname_entry.device_id)
    hostname_device = device_registry.async_get(hostname_entry.device_id)
    assert no_hostname_device is not None
    assert hostname_device is not None
    assert no_hostname_device.name == "ff:ff:ff:ff:ff:ff"
    assert no_hostname_device.connections == {
        (dr.CONNECTION_NETWORK_MAC, "ff:ff:ff:ff:ff:ff")
    }
    assert hostname_device.name == "Desktop"
    assert hostname_device.connections == {
        (dr.CONNECTION_NETWORK_MAC, "ff:ff:ff:ff:ff:fe")
    }
    assert (
        hass.states.get(no_hostname_entity_id).attributes[
            EntityStateAttribute.FRIENDLY_NAME
        ]
        == "ff:ff:ff:ff:ff:ff"
    )
    assert (
        hass.states.get(hostname_entity_id).attributes[
            EntityStateAttribute.FRIENDLY_NAME
        ]
        == "Desktop"
    )

    mock_opnsense_client.get_arp_table.return_value = [
        {**ARP[0], "hostname": "Laptop"},
        {**ARP[1], "hostname": "Workstation"},
    ]
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert device_registry.async_get(no_hostname_device.id).name == "Laptop"
    assert device_registry.async_get(hostname_device.id).name == "Workstation"
    assert (
        hass.states.get(no_hostname_entity_id).attributes[
            EntityStateAttribute.FRIENDLY_NAME
        ]
        == "Laptop"
    )
    assert (
        hass.states.get(hostname_entity_id).attributes[
            EntityStateAttribute.FRIENDLY_NAME
        ]
        == "Workstation"
    )

    # Offline clients and clients losing their hostname keep their device name
    mock_opnsense_client.get_arp_table.return_value = [ARP[0]]
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert device_registry.async_get(no_hostname_device.id).name == "Laptop"
    assert device_registry.async_get(hostname_device.id).name == "Workstation"
    state = hass.states.get(no_hostname_entity_id)
    assert state.state == STATE_HOME
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Laptop"
    state = hass.states.get(hostname_entity_id)
    assert state.state == STATE_NOT_HOME
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == "Workstation"


@pytest.mark.usefixtures("entity_registry_enabled_by_default")
async def test_reload_without_hostname_keeps_device_name(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opnsense_client: mock.AsyncMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Test a client without hostname on reload keeps its device name."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    mock_opnsense_client.get_arp_table.return_value = [{**ARP[1], "hostname": ""}]
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    device = device_registry.async_get_device_by_connection(
        (dr.CONNECTION_NETWORK_MAC, ARP[1]["mac"]), mock_config_entry.entry_id
    )
    assert device is not None
    assert device.name == "Desktop"


@pytest.mark.parametrize(
    ("new_hostname", "expected_device_name"),
    [
        pytest.param("Workstation", "Workstation", id="renamed"),
        pytest.param("", "Desktop", id="hostname_removed"),
    ],
)
async def test_disabled_tracker_device_renamed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_opnsense_client: mock.AsyncMock,
    freezer: FrozenDateTimeFactory,
    entity_registry: er.EntityRegistry,
    device_registry: dr.DeviceRegistry,
    new_hostname: str,
    expected_device_name: str,
) -> None:
    """Test the device of a disabled tracker follows hostname changes."""
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    registry_entry = entity_registry.async_get("device_tracker.desktop")
    assert registry_entry is not None
    assert registry_entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    mock_opnsense_client.get_arp_table.return_value = [
        ARP[0],
        {**ARP[1], "hostname": new_hostname},
    ]
    freezer.tick(timedelta(seconds=30))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)

    device = device_registry.async_get(registry_entry.device_id)
    assert device is not None
    assert device.name == expected_device_name
