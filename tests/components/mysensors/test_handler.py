"""Test MySensors messages received after setup."""

from collections.abc import Callable
import logging

import pytest
from pytest_homeassistant.common import MockConfigEntry, async_capture_events

from homeassistant.components.light import LightEntityStateAttribute
from homeassistant.components.mysensors import DOMAIN
from homeassistant.const import EVENT_STATE_CHANGED, EntityStateAttribute, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er


def get_child_entity_ids(
    entity_registry: er.EntityRegistry,
    config_entry: MockConfigEntry,
    node_id: int,
    child_id: int,
) -> list[str]:
    """Return the entity ids of a node child."""
    prefix = f"{config_entry.entry_id}-{node_id}-{child_id}-"
    return [
        entry.entity_id
        for entry in er.async_entries_for_config_entry(
            entity_registry, config_entry.entry_id
        )
        if entry.unique_id.startswith(prefix)
    ]


def present_node(receive_message: Callable[[str], None]) -> None:
    """Present node 1 with a sketch name and version."""
    receive_message("1;255;0;0;17;2.3.2\n")
    receive_message("1;255;3;0;11;Test Sketch\n")
    receive_message("1;255;3;0;12;1.0\n")


async def test_internal_message_without_handler(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    integration: MockConfigEntry,
    receive_message: Callable[[str], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test an internal message that the integration does not handle."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.mysensors")
    receive_message("0;255;3;0;14;Gateway startup complete.\n")
    await hass.async_block_till_done()

    assert "Node update: node 0 child 255" in caplog.text
    assert not er.async_entries_for_config_entry(entity_registry, integration.entry_id)
    assert not dr.async_entries_for_config_entry(device_registry, integration.entry_id)
    assert not [
        record for record in caplog.records if record.levelno >= logging.WARNING
    ]


async def test_node_discovery(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    integration: MockConfigEntry,
    receive_message: Callable[[str], None],
) -> None:
    """Test a node presented after setup adds the node battery sensor."""
    battery_unique_id = f"{integration.entry_id}-1-battery"
    assert not entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, battery_unique_id
    )

    receive_message("1;255;0;0;17;2.3.2\n")
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, battery_unique_id
    )
    assert entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "0"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{integration.entry_id}-1"), integration.entry_id
    )
    assert device
    assert dr.async_entries_for_config_entry(device_registry, integration.entry_id) == [
        device
    ]


@pytest.mark.parametrize(
    ("message", "heartbeat", "friendly_name"),
    [
        pytest.param(
            "1;255;3;0;22;123\n", 123, "Battery Sensor 1 Battery", id="heartbeat"
        ),
        # The device name is not updated, so the old sketch name is still in the name.
        pytest.param(
            "1;255;3;0;11;New Sketch\n",
            0,
            "Battery Sensor 1 New Sketch 1 Battery",
            id="sketch_name",
        ),
        pytest.param(
            "1;255;3;0;12;2.0\n", 0, "Battery Sensor 1 Battery", id="sketch_version"
        ),
    ],
)
@pytest.mark.usefixtures("battery_sensor")
async def test_node_update(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    integration: MockConfigEntry,
    receive_message: Callable[[str], None],
    message: str,
    heartbeat: int,
    friendly_name: str,
) -> None:
    """Test node messages update the node entities."""
    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{integration.entry_id}-1-battery"
    )
    assert entity_id
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    receive_message(message)
    await hass.async_block_till_done()

    # The battery sensor forces updates, so every write fires an event.
    assert {event.data["entity_id"] for event in events} == {entity_id}
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "42"
    assert state.attributes["heartbeat"] == heartbeat
    assert state.attributes[EntityStateAttribute.FRIENDLY_NAME] == friendly_name


async def test_child_discovery(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    entity_registry: er.EntityRegistry,
    integration: MockConfigEntry,
    receive_message: Callable[[str], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a child is discovered by a set message after the sketch name."""
    caplog.set_level(logging.DEBUG, logger="homeassistant.components.mysensors")
    receive_message("1;255;0;0;17;2.3.2\n")
    receive_message("1;1;0;0;6;Kitchen temperature\n")
    receive_message("1;1;1;0;0;20.5\n")
    await hass.async_block_till_done()

    assert "Node 1 is missing sketch name" in caplog.text
    assert not get_child_entity_ids(entity_registry, integration, 1, 1)

    receive_message("1;255;3;0;11;Test Sketch\n")
    receive_message("1;255;3;0;12;1.0\n")
    receive_message("1;1;1;0;0;21.5\n")
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        Platform.SENSOR, DOMAIN, f"{integration.entry_id}-1-1-0"
    )
    assert entity_id
    assert get_child_entity_ids(entity_registry, integration, 1, 1) == [entity_id]
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.original_name == "Kitchen temperature"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "21.5"
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, f"{integration.entry_id}-1"), integration.entry_id
    )
    assert device
    assert device.name == "Test Sketch 1"
    assert device.sw_version == "1.0"


async def test_child_type_without_platform(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    integration: MockConfigEntry,
    receive_message: Callable[[str], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a child with a known type that no platform supports."""
    present_node(receive_message)
    # S_HEATER with V_HVAC_FLOW_STATE.
    receive_message("1;1;0;0;14;\n")
    receive_message("1;1;1;0;21;Off\n")
    await hass.async_block_till_done()

    assert "Child type 14 is not supported" in caplog.text
    assert not get_child_entity_ids(entity_registry, integration, 1, 1)


@pytest.mark.parametrize(
    ("config_entry", "missing_value_type"),
    [
        pytest.param("2.3", "V_STATUS", id="v_percentage_v_status"),
        pytest.param("1.4", "V_LIGHT", id="v_dimmer_v_light"),
    ],
    indirect=["config_entry"],
)
async def test_child_invalid_schema(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    integration: MockConfigEntry,
    receive_message: Callable[[str], None],
    caplog: pytest.LogCaptureFixture,
    missing_value_type: str,
) -> None:
    """Test a dimmer child is only added when it has all required values."""
    present_node(receive_message)
    # Value type 3 is V_PERCENTAGE in 2.3 and V_DIMMER in 1.4.
    receive_message("1;1;0;0;4;\n")
    receive_message("1;1;1;0;3;40\n")
    await hass.async_block_till_done()

    assert f"S_DIMMER requires value_type {missing_value_type}" in caplog.text
    assert not get_child_entity_ids(entity_registry, integration, 1, 1)

    receive_message("1;1;1;0;2;1\n")
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, f"{integration.entry_id}-1-1-3"
    )
    assert entity_id
    entity_entry = entity_registry.async_get(entity_id)
    assert entity_entry
    assert entity_entry.original_name == "Test Sketch 1 1"
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"
    assert state.attributes[LightEntityStateAttribute.BRIGHTNESS] == 102
