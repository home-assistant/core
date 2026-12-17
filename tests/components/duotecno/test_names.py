"""Test the names of the duotecno entities and devices."""

from unittest.mock import MagicMock

from duotecno.unit import ControlUnit
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant

from .conftest import mock_unit, setup_units


async def test_line_breaks(
    hass: HomeAssistant, mock_get_units: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test the line break character of Duotecno names is shown as a space."""
    unit = mock_unit(ControlUnit, 5, "Breakfast|short")
    unit.get_node_name.return_value = "Ground|floor"
    await setup_units(hass, mock_config_entry, mock_get_units, unit)

    state = hass.states.get("binary_sensor.ground_floor_breakfast_short")
    assert state is not None
    assert (
        state.attributes[EntityStateAttribute.FRIENDLY_NAME]
        == "Ground floor Breakfast short"
    )
