"""Provide tests for mysensors binary sensor platform."""

from collections.abc import Callable

from mysensors.sensor import Sensor
import pytest

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant


async def test_door_sensor(
    hass: HomeAssistant,
    door_sensor: Sensor,
    receive_message: Callable[[str], None],
) -> None:
    """Test a door sensor."""
    entity_id = "binary_sensor.door_sensor_1_1"

    state = hass.states.get(entity_id)

    assert state
    assert state.state == "off"
    assert (
        state.attributes[EntityStateAttribute.DEVICE_CLASS]
        == BinarySensorDeviceClass.DOOR
    )
    assert state.attributes["battery_level"] == 0

    receive_message("1;1;1;0;16;1\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == "on"

    receive_message("1;1;1;0;16;0\n")
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)

    assert state
    assert state.state == "off"


@pytest.mark.usefixtures("integration")
@pytest.mark.parametrize(
    ("child_type", "device_class"),
    [
        pytest.param(0, BinarySensorDeviceClass.DOOR, id="S_DOOR"),
        pytest.param(1, BinarySensorDeviceClass.MOTION, id="S_MOTION"),
        pytest.param(2, BinarySensorDeviceClass.SMOKE, id="S_SMOKE"),
        pytest.param(31, BinarySensorDeviceClass.SAFETY, id="S_SPRINKLER"),
        pytest.param(32, BinarySensorDeviceClass.SAFETY, id="S_WATER_LEAK"),
        pytest.param(33, BinarySensorDeviceClass.SOUND, id="S_SOUND"),
        pytest.param(34, BinarySensorDeviceClass.VIBRATION, id="S_VIBRATION"),
        pytest.param(35, BinarySensorDeviceClass.MOISTURE, id="S_MOISTURE"),
    ],
)
async def test_binary_sensor_device_class(
    hass: HomeAssistant,
    receive_message: Callable[[str], None],
    child_type: int,
    device_class: BinarySensorDeviceClass,
) -> None:
    """Test the device class of the binary sensor of a child type."""
    receive_message("1;255;0;0;17;2.3.2\n")
    receive_message("1;255;3;0;11;Test Sketch\n")
    receive_message(f"1;1;0;0;{child_type};\n")
    receive_message("1;1;1;0;16;1\n")
    await hass.async_block_till_done()

    state = hass.states.get("binary_sensor.test_sketch_1_1")

    assert state
    assert state.state == "on"
    assert state.attributes[EntityStateAttribute.DEVICE_CLASS] == device_class
