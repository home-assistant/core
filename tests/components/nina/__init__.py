"""Tests for the Nina integration."""

from copy import deepcopy
from unittest.mock import AsyncMock, patch

from pynina import RegionUpdate, Warning
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.nina.const import CONF_REGIONS
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant


async def setup_platform(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Set up the NINA platforms."""
    mock_nina_class.update.return_value = {
        region: RegionUpdate(warnings=deepcopy(nina_warnings))
        for region in config_entry.data.get(CONF_REGIONS, {})
    }

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED


async def setup_single_platform(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    platform: Platform | None,
    mock_nina_class: AsyncMock,
    nina_warnings: list[Warning],
) -> None:
    """Set up a single NINA platform."""
    mock_nina_class.update.return_value = {
        region: RegionUpdate(warnings=deepcopy(nina_warnings))
        for region in config_entry.data.get(CONF_REGIONS, {})
    }

    platforms = [platform] if platform else []

    with patch("homeassistant.components.nina.PLATFORMS", platforms):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
