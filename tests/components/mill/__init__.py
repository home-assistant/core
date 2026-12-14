"""Tests for Mill."""

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant

CLOUD_HEATER_ID = "dev_id"
CLOUD_HEATER_NAME = "Cloud heater"
LOCAL_IP_ADDRESS = "192.0.2.1"
LOCAL_MAC_ADDRESS = "aa:bb:cc:dd:ee:ff"
USERNAME = "user"
PASSWORD = "password"


async def setup_integration(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Set up the Mill integration through Home Assistant."""
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
