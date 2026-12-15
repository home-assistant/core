"""Tests for the Elexa Guardian sensor platform."""

import pytest

from homeassistant.components.sensor import ATTR_STATE_CLASS, SensorDeviceClass
from homeassistant.const import ATTR_DEVICE_CLASS, Platform
from homeassistant.core import HomeAssistant


@pytest.fixture(name="platforms")
def platforms_fixture() -> list[Platform]:
    """Define a platforms fixture."""
    return [Platform.SENSOR]


@pytest.mark.freeze_time("2026-01-01 12:00:00+00:00")
@pytest.mark.usefixtures("config_entry", "setup_guardian")
async def test_uptime_sensor(hass: HomeAssistant) -> None:
    """Test that the Guardian uptime sensor reports an absolute UTC timestamp."""
    state = hass.states.get("sensor.guardian_valve_controller_3456_uptime")
    assert state is not None
    # system_diagnostics_data.json has "uptime": 41 (minutes).
    assert state.state == "2026-01-01T11:19:00+00:00"
    assert state.attributes[ATTR_DEVICE_CLASS] == SensorDeviceClass.TIMESTAMP
    assert ATTR_STATE_CLASS not in state.attributes
