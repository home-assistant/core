"""Test the duotecno binary sensor platform."""

from unittest.mock import MagicMock

from duotecno.unit import ControlUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant

from .conftest import mock_unit, setup_units


@pytest.mark.parametrize(
    ("unit_device_class", "device_class"),
    [
        ("door", "door"),
        ("motion", "motion"),
        ("", None),
        ("garage", None),
    ],
)
async def test_device_class(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
    unit_device_class: str,
    device_class: str | None,
) -> None:
    """Test the installer's device class is used when it is a binary sensor class."""
    unit = mock_unit(ControlUnit, 1, "Unit", device_class=unit_device_class)
    await setup_units(hass, mock_config_entry, mock_get_units, unit)

    state = hass.states.get("binary_sensor.ground_floor_unit")
    assert state is not None
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class
