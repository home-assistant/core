"""Test the duotecno binary sensor platform."""

from datetime import timedelta
from unittest.mock import MagicMock, patch

from duotecno.unit import ControlUnit
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed

from homeassistant.const import STATE_OFF, STATE_ON, EntityStateAttribute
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


async def _report(
    hass: HomeAssistant, unit: MagicMock, on: bool, error: bool = False
) -> str:
    """Let the unit report a new input state, and return the entity's state."""
    unit.is_on.return_value = on
    unit.is_error.return_value = error
    await unit.on_status_update.call_args.args[0]()
    state = hass.states.get("binary_sensor.ground_floor_hall")
    assert state is not None
    return state.state


async def _wait(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: int
) -> str:
    """Let time pass, and return the entity's state."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    state = hass.states.get("binary_sensor.ground_floor_hall")
    assert state is not None
    return state.state


async def test_motion_hold(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test a motion pulse is held on for a minute, and longer on new motion."""
    motion = mock_unit(
        ControlUnit, 1, "Hall", device_class="motion", is_on=True, is_error=False
    )
    await setup_units(hass, mock_config_entry, mock_get_units, motion)

    assert await _report(hass, motion, on=True) == STATE_OFF
    assert await _report(hass, motion, on=False) == STATE_ON
    assert await _report(hass, motion, on=True) == STATE_ON
    assert await _wait(hass, freezer, 40) == STATE_ON

    assert await _report(hass, motion, on=False) == STATE_ON
    assert await _report(hass, motion, on=True) == STATE_ON
    assert await _wait(hass, freezer, 40) == STATE_ON
    assert await _wait(hass, freezer, 21) == STATE_OFF


async def test_motion_stays_on(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test motion seen for longer than a minute stays on until it ends."""
    motion = mock_unit(
        ControlUnit, 1, "Hall", device_class="motion", is_on=True, is_error=False
    )
    await setup_units(hass, mock_config_entry, mock_get_units, motion)

    assert await _report(hass, motion, on=False) == STATE_ON
    assert await _wait(hass, freezer, 90) == STATE_ON
    assert await _report(hass, motion, on=True) == STATE_OFF


async def test_motion_during_setup(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Test motion that is seen while setting up is held on too."""
    motion = mock_unit(
        ControlUnit, 1, "Hall", device_class="motion", is_on=False, is_error=False
    )
    await setup_units(hass, mock_config_entry, mock_get_units, motion)

    assert await _report(hass, motion, on=True) == STATE_ON
    assert await _wait(hass, freezer, 61) == STATE_OFF


async def test_motion_unknown_during_setup(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an input without a known state yet is not seen as motion."""
    motion = mock_unit(
        ControlUnit,
        1,
        "Hall",
        device_class="motion",
        is_on=False,
        is_error=False,
        is_available=False,
    )
    await setup_units(hass, mock_config_entry, mock_get_units, motion)

    motion.is_available.return_value = True
    assert await _report(hass, motion, on=True) == STATE_OFF


async def test_motion_error(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a motion input in error is not seen as motion."""
    motion = mock_unit(
        ControlUnit, 1, "Hall", device_class="motion", is_on=True, is_error=False
    )
    await setup_units(hass, mock_config_entry, mock_get_units, motion)

    assert await _report(hass, motion, on=False, error=True) == STATE_OFF


async def test_motion_hold_unload(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the hold timer is cancelled when the entry is unloaded."""
    motion = mock_unit(
        ControlUnit, 1, "Hall", device_class="motion", is_on=True, is_error=False
    )
    await setup_units(hass, mock_config_entry, mock_get_units, motion)
    with patch(
        "homeassistant.components.duotecno.binary_sensor.async_call_later"
    ) as call_later:
        assert await _report(hass, motion, on=False) == STATE_ON
    call_later.return_value.assert_not_called()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    call_later.return_value.assert_called_once_with()


async def test_other_input(
    hass: HomeAssistant,
    mock_get_units: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test an input with another device class follows the unit."""
    door = mock_unit(ControlUnit, 1, "Hall", device_class="door", is_on=False)
    await setup_units(hass, mock_config_entry, mock_get_units, door)

    assert await _report(hass, door, on=False) == STATE_OFF
    assert await _report(hass, door, on=True) == STATE_ON
    assert await _report(hass, door, on=False) == STATE_OFF
