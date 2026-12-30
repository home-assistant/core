"""Tests for the Grandstream Home integration."""

from unittest.mock import patch

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant


async def init_integration(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set up the Grandstream Home integration in Home Assistant."""
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def setup_with_selected_platforms(
    hass: HomeAssistant, entry: MockConfigEntry, platforms: list[Platform]
) -> None:
    """Set up the Grandstream Home integration with the selected platforms."""
    entry.add_to_hass(hass)

    with patch("homeassistant.components.grandstream_home.PLATFORMS", platforms):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
