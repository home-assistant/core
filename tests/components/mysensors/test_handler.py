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
    receive_message("1;1;1;0;3;30\n")
    receive_message("1;1;1;0;3;40\n")
    await hass.async_block_till_done()

    # The warning is not repeated for each message.
    assert caplog.text.count(f"S_DIMMER requires value_type {missing_value_type}") == 1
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


@pytest.mark.parametrize(
    ("child_type", "child_type_name", "value_type", "payload"),
    [
        pytest.param(26, "S_RGB_LIGHT", 40, "ff0000", id="S_RGB_LIGHT"),
        pytest.param(27, "S_RGBW_LIGHT", 41, "ff000000", id="S_RGBW_LIGHT"),
    ],
)
async def test_color_light_requires_status(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    integration: MockConfigEntry,
    receive_message: Callable[[str], None],
    caplog: pytest.LogCaptureFixture,
    child_type: int,
    child_type_name: str,
    value_type: int,
    payload: str,
) -> None:
    """Test a color light child is only added when it has a status."""
    present_node(receive_message)
    receive_message(f"1;1;0;0;{child_type};\n")
    receive_message(f"1;1;1;0;{value_type};{payload}\n")
    await hass.async_block_till_done()

    assert f"{child_type_name} requires value_type V_STATUS" in caplog.text
    assert not get_child_entity_ids(entity_registry, integration, 1, 1)

    receive_message("1;1;1;0;2;1\n")
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        Platform.LIGHT, DOMAIN, f"{integration.entry_id}-1-1-{value_type}"
    )
    assert entity_id
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "on"


async def test_child_update_other_platform(
    hass: HomeAssistant,
    integration: MockConfigEntry,
    receive_message: Callable[[str], None],
) -> None:
    """Test a value of one platform also updates the entity of another platform."""
    present_node(receive_message)
    # S_DOOR with V_TRIPPED and V_ARMED.
    receive_message("1;1;0;0;0;\n")
    receive_message("1;1;1;0;16;0\n")
    receive_message("1;1;1;0;15;0\n")
    await hass.async_block_till_done()

    state = hass.states.get("switch.test_sketch_1_1")
    assert state
    assert state.attributes["V_TRIPPED"] == "off"

    receive_message("1;1;1;0;16;1\n")
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.test_sketch_1_1")
    assert state
    assert state.state == "on"
    state = hass.states.get("switch.test_sketch_1_1")
    assert state
    assert state.attributes["V_TRIPPED"] == "on"


@pytest.mark.usefixtures("integration")
async def test_temperature_updates_only_its_sensor(
    hass: HomeAssistant,
    receive_message: Callable[[str], None],
) -> None:
    """Test a temperature, with value type 0, does not update other sensors."""
    present_node(receive_message)
    # S_WATER_QUALITY with V_PH and V_TEMP.
    receive_message("1;1;0;0;39;\n")
    receive_message("1;1;1;0;51;7\n")
    await hass.async_block_till_done()
    receive_message("1;1;1;0;0;20\n")
    await hass.async_block_till_done()
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    receive_message("1;1;1;0;0;21\n")
    await hass.async_block_till_done()

    assert [event.data["entity_id"] for event in events] == ["sensor.test_sketch_1_1_2"]
    state = hass.states.get("sensor.test_sketch_1_1_2")
    assert state
    assert state.state == "21"


@pytest.mark.usefixtures("integration")
async def test_child_update_same_platform(
    hass: HomeAssistant,
    receive_message: Callable[[str], None],
) -> None:
    """Test which sensors of a child are updated by a value."""
    present_node(receive_message)
    # S_WIND with V_WIND and V_GUST.
    receive_message("1;1;0;0;9;\n")
    receive_message("1;1;1;0;8;5\n")
    await hass.async_block_till_done()
    receive_message("1;1;1;0;9;7\n")
    await hass.async_block_till_done()
    events = async_capture_events(hass, EVENT_STATE_CHANGED)

    # A value with its own sensor only updates that sensor.
    receive_message("1;1;1;0;8;6\n")
    await hass.async_block_till_done()

    assert [event.data["entity_id"] for event in events] == ["sensor.test_sketch_1_1"]
    state = hass.states.get("sensor.test_sketch_1_1")
    assert state
    assert state.state == "6"
    events.clear()

    # V_UNIT_PREFIX has no sensor and updates all sensors of the child.
    receive_message("1;1;1;0;43;knots\n")
    await hass.async_block_till_done()

    assert {event.data["entity_id"] for event in events} == {
        "sensor.test_sketch_1_1",
        "sensor.test_sketch_1_1_2",
    }
    for entity_id in ("sensor.test_sketch_1_1", "sensor.test_sketch_1_1_2"):
        state = hass.states.get(entity_id)
        assert state
        assert state.attributes[EntityStateAttribute.UNIT_OF_MEASUREMENT] == "knots"


@pytest.mark.parametrize(
    ("child_type", "values", "expected_entities"),
    [
        pytest.param(
            0, [(15, "1"), (16, "1")], {"switch-15", "binary_sensor-16"}, id="S_DOOR"
        ),
        pytest.param(
            1, [(15, "1"), (16, "1")], {"switch-15", "binary_sensor-16"}, id="S_MOTION"
        ),
        pytest.param(
            2, [(15, "1"), (16, "1")], {"switch-15", "binary_sensor-16"}, id="S_SMOKE"
        ),
        pytest.param(3, [(2, "1")], {"switch-2"}, id="S_BINARY"),
        pytest.param(4, [(2, "1"), (3, "1")], {"light-3"}, id="S_DIMMER"),
        pytest.param(6, [(0, "1")], {"sensor-0"}, id="S_TEMP"),
        pytest.param(7, [(1, "1")], {"sensor-1"}, id="S_HUM"),
        pytest.param(8, [(4, "1"), (5, "1")], {"sensor-4", "sensor-5"}, id="S_BARO"),
        pytest.param(
            9,
            [(8, "1"), (9, "1"), (10, "1")],
            {"sensor-8", "sensor-9", "sensor-10"},
            id="S_WIND",
        ),
        pytest.param(10, [(6, "1"), (7, "1")], {"sensor-6", "sensor-7"}, id="S_RAIN"),
        pytest.param(11, [(11, "1")], {"sensor-11"}, id="S_UV"),
        pytest.param(
            12, [(12, "1"), (14, "1")], {"sensor-12", "sensor-14"}, id="S_WEIGHT"
        ),
        pytest.param(
            13,
            [(17, "1"), (18, "1"), (54, "1"), (55, "1"), (56, "1")],
            {"sensor-17", "sensor-18", "sensor-54", "sensor-55", "sensor-56"},
            id="S_POWER",
        ),
        pytest.param(15, [(13, "1")], {"sensor-13"}, id="S_DISTANCE"),
        pytest.param(
            16, [(23, "1"), (37, "1")], {"sensor-23", "sensor-37"}, id="S_LIGHT_LEVEL"
        ),
        pytest.param(19, [(36, "1")], {"switch-36"}, id="S_LOCK"),
        pytest.param(
            20,
            [(32, "1"), (33, "1"), (50, "1")],
            {"remote-32", "sensor-33", "sensor-50"},
            id="S_IR",
        ),
        pytest.param(
            21, [(34, "1"), (35, "1")], {"sensor-34", "sensor-35"}, id="S_WATER"
        ),
        pytest.param(22, [(37, "1")], {"sensor-37"}, id="S_AIR_QUALITY"),
        pytest.param(
            23,
            [(24, "1"), (25, "1"), (26, "1"), (27, "1"), (28, "1"), (48, "1")],
            {
                "sensor-24",
                "sensor-25",
                "sensor-26",
                "sensor-27",
                "sensor-28",
                "sensor-48",
            },
            id="S_CUSTOM",
        ),
        pytest.param(24, [(37, "1")], {"sensor-37"}, id="S_DUST"),
        pytest.param(
            25,
            [(19, "1"), (20, "1")],
            {"sensor-19", "sensor-20"},
            id="S_SCENE_CONTROLLER",
        ),
        pytest.param(26, [(2, "1"), (40, "ff0000")], {"light-40"}, id="S_RGB_LIGHT"),
        pytest.param(27, [(2, "1"), (41, "ff000000")], {"light-41"}, id="S_RGBW_LIGHT"),
        pytest.param(28, [(40, "ff0000")], {"sensor-40"}, id="S_COLOR_SENSOR"),
        pytest.param(29, [(21, "Off")], {"climate-21"}, id="S_HVAC"),
        pytest.param(
            30,
            [(14, "1"), (38, "1"), (39, "1")],
            {"sensor-14", "sensor-38", "sensor-39"},
            id="S_MULTIMETER",
        ),
        pytest.param(
            31,
            [(2, "1"), (16, "1")],
            {"switch-2", "binary_sensor-16"},
            id="S_SPRINKLER",
        ),
        pytest.param(
            32,
            [(15, "1"), (16, "1")],
            {"switch-15", "binary_sensor-16"},
            id="S_WATER_LEAK",
        ),
        pytest.param(
            33,
            [(15, "1"), (16, "1"), (37, "1")],
            {"switch-15", "binary_sensor-16", "sensor-37"},
            id="S_SOUND",
        ),
        pytest.param(
            34,
            [(15, "1"), (16, "1"), (37, "1")],
            {"switch-15", "binary_sensor-16", "sensor-37"},
            id="S_VIBRATION",
        ),
        pytest.param(
            35,
            [(15, "1"), (16, "1"), (37, "1")],
            {"switch-15", "binary_sensor-16", "sensor-37"},
            id="S_MOISTURE",
        ),
        pytest.param(36, [(47, "1")], {"sensor-47", "text-47"}, id="S_INFO"),
        pytest.param(
            37, [(34, "1"), (35, "1")], {"sensor-34", "sensor-35"}, id="S_GAS"
        ),
        pytest.param(
            38, [(49, "1,2,3")], {"device_tracker-49", "sensor-49"}, id="S_GPS"
        ),
        pytest.param(
            39,
            [(0, "1"), (2, "1"), (51, "1"), (52, "1"), (53, "1")],
            {"sensor-0", "switch-2", "sensor-51", "sensor-52", "sensor-53"},
            id="S_WATER_QUALITY",
        ),
    ],
)
async def test_child_discovery_mapping(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    integration: MockConfigEntry,
    receive_message: Callable[[str], None],
    child_type: int,
    values: list[tuple[int, str]],
    expected_entities: set[str],
) -> None:
    """Test the platform and value type of the entities of each child type."""
    present_node(receive_message)
    receive_message(f"1;1;0;0;{child_type};\n")
    for value_type, payload in values:
        receive_message(f"1;1;1;0;{value_type};{payload}\n")
    await hass.async_block_till_done()

    # The value type is the last part of the unique id.
    assert {
        f"{entry.domain}-{entry.unique_id.rpartition('-')[2]}"
        for entry in er.async_entries_for_config_entry(
            entity_registry, integration.entry_id
        )
        if not entry.unique_id.endswith("-battery")
    } == expected_entities


# The value types are named V_LIGHT and V_DIMMER in protocol version 1.4.
@pytest.mark.parametrize("config_entry", ["1.4", "2.3", "2.4"], indirect=True)
@pytest.mark.parametrize(
    ("value_type", "payload"),
    [pytest.param(2, "1", id="V_STATUS"), pytest.param(3, "50", id="V_PERCENTAGE")],
)
async def test_cover_discovery(
    hass: HomeAssistant,
    entity_registry: er.EntityRegistry,
    integration: MockConfigEntry,
    receive_message: Callable[[str], None],
    value_type: int,
    payload: str,
) -> None:
    """Test the entity of a cover for each value type that reports its state."""
    present_node(receive_message)
    receive_message("1;1;0;0;5;\n")
    receive_message(f"1;1;1;0;{value_type};{payload}\n")
    await hass.async_block_till_done()

    entity_id = entity_registry.async_get_entity_id(
        Platform.COVER, DOMAIN, f"{integration.entry_id}-1-1-{value_type}"
    )
    assert entity_id
    assert get_child_entity_ids(entity_registry, integration, 1, 1) == [entity_id]
    state = hass.states.get(entity_id)
    assert state
    assert state.state == "open"
