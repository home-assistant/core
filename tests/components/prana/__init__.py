"""Mock inputs for Prana tests."""

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant

# Use with @pytest.mark.parametrize to run a test against a Prana Neo device.
NEO_FIXTURES = pytest.mark.parametrize(
    ("device_info_fixture", "state_fixture"),
    [("device_info_neo.json", "state_neo.json")],
)


async def async_init_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Set up the Prana integration for testing."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
