"""Binary sensor tests for the Dremel 3D Printer integration."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.const import ATTR_DEVICE_CLASS, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant


@pytest.mark.usefixtures("connection", "entity_registry_enabled_by_default")
async def test_binary_sensors(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test we get binary sensor data."""
    await hass.config_entries.async_setup(config_entry.entry_id)
    state = hass.states.get("binary_sensor.dremel_3d45_door")
    assert state.attributes.get(ATTR_DEVICE_CLASS) == BinarySensorDeviceClass.DOOR
    assert state.state == STATE_OFF
    state = hass.states.get("binary_sensor.dremel_3d45_running")
    assert state.state == STATE_ON
    assert state.attributes.get(ATTR_DEVICE_CLASS) == BinarySensorDeviceClass.RUNNING
