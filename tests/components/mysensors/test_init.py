"""Test function in __init__.py."""

from collections.abc import Callable
from unittest.mock import MagicMock

from mysensors import BaseSyncGateway
from mysensors.sensor import Sensor
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.mysensors import DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component


async def test_load_unload(
    hass: HomeAssistant,
    door_sensor: Sensor,
    transport: MagicMock,
    integration: MockConfigEntry,
    receive_message: Callable[[str], None],
) -> None:
    """Test loading and unloading the MySensors config entry."""
    config_entry = integration

    assert config_entry.state is ConfigEntryState.LOADED

    entity_id = "binary_sensor.door_sensor_1_1"
    state = hass.states.get(entity_id)

    assert state
    assert state.state != STATE_UNAVAILABLE

    receive_message("1;1;1;0;16;1\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state != STATE_UNAVAILABLE

    assert await hass.config_entries.async_unload(config_entry.entry_id)

    assert transport.return_value.disconnect.call_count == 1

    state = hass.states.get(entity_id)

    assert state
    assert state.state == STATE_UNAVAILABLE

    receive_message("1;1;1;0;16;1\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == STATE_UNAVAILABLE


@pytest.mark.usefixtures("door_sensor")
async def test_reload(
    hass: HomeAssistant,
    transport: MagicMock,
    integration: MockConfigEntry,
) -> None:
    """Test reloading the MySensors config entry recreates entities."""
    config_entry = integration

    entity_id = "binary_sensor.door_sensor_1_1"
    state = hass.states.get(entity_id)

    assert state
    assert state.state != STATE_UNAVAILABLE

    assert await hass.config_entries.async_reload(config_entry.entry_id)

    assert config_entry.state is ConfigEntryState.LOADED
    assert transport.return_value.disconnect.call_count == 1

    state = hass.states.get(entity_id)

    assert state
    assert state.state != STATE_UNAVAILABLE


@pytest.mark.usefixtures("text_node", "integration")
async def test_disabling_entity_keeps_other_platforms_dev_id(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    receive_message: Callable[[str], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test that disabling one entity does not discard another platform's dev id.

    An S_INFO/V_TEXT child is set up on both the sensor and text platforms, sharing
    the same dev id. Disabling only the text entity must not discard that dev id
    for the sensor platform too, or the next message for it would make the
    integration attempt to recreate the still-loaded sensor entity as a duplicate.
    """
    sensor_entity_id = "sensor.text_node_1_1"
    text_entity_id = "text.text_node_1_1"

    assert hass.states.get(sensor_entity_id)
    assert hass.states.get(text_entity_id)

    entity_registry.async_update_entity(
        text_entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()

    assert not hass.states.get(text_entity_id)
    assert hass.states.get(sensor_entity_id)

    receive_message("1;1;1;0;47;test\n")
    await hass.async_block_till_done()

    assert "already exists" not in caplog.text
    assert hass.states.get(sensor_entity_id)
    assert not hass.states.get(text_entity_id)

    text_entry = entity_registry.async_get(text_entity_id)
    assert text_entry
    assert text_entry.disabled_by is er.RegistryEntryDisabler.USER


async def test_remove_config_entry_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    gps_sensor: Sensor,
    integration: MockConfigEntry,
    gateway: BaseSyncGateway,
    hass_ws_client: WebSocketGenerator,
    receive_message: Callable[[str], None],
) -> None:
    """Test that a device can be removed ok, and discovered again."""
    entity_id = "sensor.gps_sensor_1_1"
    battery_entity_id = "sensor.gps_sensor_1_battery"
    node_id = 1
    config_entry = integration
    assert await async_setup_component(hass, "config", {})
    await hass.async_block_till_done()

    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{config_entry.entry_id}-{node_id}"), config_entry.entry_id
    )
    state = hass.states.get(entity_id)

    assert gateway.sensors
    assert gateway.sensors[node_id]
    assert device_entry
    assert state

    client = await hass_ws_client(hass)
    response = await client.remove_device(device_entry.id)
    assert response["success"]
    await hass.async_block_till_done()

    assert node_id not in gateway.sensors
    assert gateway.tasks.persistence.need_save is True
    assert not device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{config_entry.entry_id}-1"), config_entry.entry_id
    )
    assert not entity_registry.async_get(entity_id)
    assert not hass.states.get(entity_id)
    assert not entity_registry.async_get(battery_entity_id)
    assert not hass.states.get(battery_entity_id)

    receive_message("1;255;0;0;17;2.3.2\n")
    receive_message("1;255;3;0;11;GPS Sensor\n")
    receive_message("1;1;0;0;38;\n")
    receive_message("1;1;1;0;49;40.741894,-73.989311,12\n")
    await hass.async_block_till_done()

    assert entity_registry.async_get(entity_id)
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "40.741894,-73.989311,12"
    assert entity_registry.async_get(battery_entity_id)
    assert hass.states.get(battery_entity_id)


@pytest.mark.usefixtures("cover_node_binary")
async def test_remove_config_entry_device_cover(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    integration: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    receive_message: Callable[[str], None],
) -> None:
    """Test that a cover is discovered again after its device was removed."""
    entity_id = "cover.cover_node_1_1"
    assert await async_setup_component(hass, "config", {})
    await hass.async_block_till_done()
    assert hass.states.get(entity_id)
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{integration.entry_id}-1"), integration.entry_id
    )
    assert device_entry

    client = await hass_ws_client(hass)
    response = await client.remove_device(device_entry.id)
    assert response["success"]
    await hass.async_block_till_done()
    assert not hass.states.get(entity_id)

    receive_message("1;255;0;0;17;2.3.2\n")
    receive_message("1;255;3;0;11;Cover Node\n")
    receive_message("1;1;0;0;5;\n")
    receive_message("1;1;1;0;2;1\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state
    assert state.state == "open"


async def test_remove_config_entry_device_rejects_child_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    integration: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test that removing an unexpected child device is rejected."""
    config_entry = integration
    assert await async_setup_component(hass, "config", {})

    parent_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "test_parent_device")},
    )
    child_device = device_registry.async_get_or_create_child(
        config_entry_id=config_entry.entry_id,
        identifiers={(DOMAIN, "test_child_device")},
        parent_device_id=parent_device.id,
    )

    client = await hass_ws_client(hass)
    response = await client.remove_device(child_device.id)
    assert not response["success"]
    assert (
        response["error"]["message"]
        == "Failed to remove device entry, rejected by integration"
    )
    assert device_registry.async_get(child_device.id)


async def test_remove_config_entry_device_entry_not_loaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    gps_sensor: Sensor,
    integration: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Test that removing a device fails when the config entry is not loaded."""
    config_entry = integration
    assert await async_setup_component(hass, "config", {})
    device_entry = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{config_entry.entry_id}-1"), config_entry.entry_id
    )
    assert device_entry

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    client = await hass_ws_client(hass)
    response = await client.remove_device(device_entry.id)

    assert not response["success"]
    assert (
        response["error"]["message"]
        == "The gateway is not loaded. Reload the integration and try again"
    )
    assert device_registry.async_get(device_entry.id)


STALE_DEVICE_IDENTIFIERS = pytest.mark.parametrize(
    ("identifier_domain", "identifier_template"),
    [
        pytest.param(DOMAIN, "other_gateway_id-1", id="other_gateway"),
        pytest.param(DOMAIN, "{entry_id}-not_a_node", id="invalid_node_id"),
        pytest.param("other_domain", "{entry_id}-1", id="no_mysensors_identifier"),
    ],
)


@STALE_DEVICE_IDENTIFIERS
async def test_remove_config_entry_device_stale_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    gps_sensor: Sensor,
    integration: MockConfigEntry,
    gateway: BaseSyncGateway,
    hass_ws_client: WebSocketGenerator,
    identifier_domain: str,
    identifier_template: str,
) -> None:
    """Test that a stale device is removed without touching the gateway."""
    entity_id = "sensor.gps_sensor_1_1"
    node_id = 1
    config_entry = integration
    assert await async_setup_component(hass, "config", {})
    stale_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={
            (
                identifier_domain,
                identifier_template.format(entry_id=config_entry.entry_id),
            )
        },
    )
    assert node_id in gateway.sensors
    assert hass.states.get(entity_id)

    client = await hass_ws_client(hass)
    response = await client.remove_device(stale_device.id)
    await hass.async_block_till_done()

    assert response["success"]
    assert not device_registry.async_get(stale_device.id)
    assert node_id in gateway.sensors
    assert device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{config_entry.entry_id}-{node_id}"), config_entry.entry_id
    )
    assert hass.states.get(entity_id)


@STALE_DEVICE_IDENTIFIERS
async def test_remove_config_entry_device_stale_device_entry_not_loaded(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    integration: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
    identifier_domain: str,
    identifier_template: str,
) -> None:
    """Test that a stale device can be removed when the config entry is not loaded."""
    config_entry = integration
    assert await async_setup_component(hass, "config", {})
    stale_device = device_registry.async_get_or_create(
        config_entry_id=config_entry.entry_id,
        identifiers={
            (
                identifier_domain,
                identifier_template.format(entry_id=config_entry.entry_id),
            )
        },
    )
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED

    client = await hass_ws_client(hass)
    response = await client.remove_device(stale_device.id)

    assert response["success"]
    assert not device_registry.async_get(stale_device.id)


@pytest.mark.parametrize("config_entry", ["1.4"], indirect=True)
@pytest.mark.usefixtures("text_node")
async def test_persistent_child_with_unknown_type(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a persistent child with a type the protocol version does not know."""
    assert integration.state is ConfigEntryState.LOADED
    # S_INFO (36) is not in protocol 1.4.
    assert "Child type 36 is not supported" in [
        record.getMessage() for record in caplog.get_records("setup")
    ]
    assert [
        entry.unique_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, integration.entry_id
        )
    ] == [f"{integration.entry_id}-1-battery"]


@pytest.mark.usefixtures("transport")
async def test_persistent_child_with_invalid_value(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    door_sensor: Sensor,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a persistent child with a value that is not valid for its type."""
    # V_TRIPPED must be 0 or 1.
    door_sensor.children[1].values[16] = "2"
    config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert "on node 1, binary_sensor platform" in caplog.text
    assert [
        entry.unique_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
    ] == [f"{config_entry.entry_id}-1-battery"]
