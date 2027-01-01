"""Test the duotecno base entity."""

from unittest.mock import MagicMock

from duotecno.unit import ControlUnit
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant

from .conftest import mock_unit, setup_units


async def test_unsubscribe_on_unload(
    hass: HomeAssistant, mock_get_units: MagicMock, mock_config_entry: MockConfigEntry
) -> None:
    """Test entities stop listening to their unit when unloaded."""
    unit = mock_unit(ControlUnit, 5, "Front door")
    await setup_units(hass, mock_config_entry, mock_get_units, unit)
    unit.remove_status_update.assert_not_called()

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    unit.remove_status_update.assert_called_once_with(
        unit.on_status_update.call_args.args[0]
    )
