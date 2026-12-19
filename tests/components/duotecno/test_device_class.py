"""Test the device classes of the duotecno entities."""

from unittest.mock import MagicMock

from duotecno.unit import ControlUnit, DuoswitchUnit, SwitchUnit
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.const import EntityStateAttribute
from homeassistant.core import HomeAssistant

from .conftest import mock_unit, setup_units


@pytest.mark.parametrize(
    ("platform", "unit_class", "unit_device_class", "device_class"),
    [
        ("binary_sensor", ControlUnit, "door", "door"),
        ("binary_sensor", ControlUnit, "", None),
        ("binary_sensor", ControlUnit, "garage", None),
        ("cover", DuoswitchUnit, "garage", "garage"),
        ("cover", DuoswitchUnit, "", None),
        ("switch", SwitchUnit, "outlet", "outlet"),
        ("switch", SwitchUnit, "", None),
    ],
)
async def test_device_class(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
    platform: str,
    unit_class: type,
    unit_device_class: str,
    device_class: str | None,
) -> None:
    """Test the installer's device class is used when the platform knows it."""
    unit = mock_unit(unit_class, 1, "Unit", device_class=unit_device_class)
    await setup_units(hass, mock_config_entry, mock_get_units, unit)

    state = hass.states.get(f"{platform}.ground_floor_unit")
    assert state is not None
    assert state.attributes.get(EntityStateAttribute.DEVICE_CLASS) == device_class
