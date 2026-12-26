"""Common methods used across tests for Freebox."""

from unittest.mock import patch

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.freebox.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant

from .const import MOCK_HOST, MOCK_PORT


def add_mock_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Add a Freebox config entry."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: MOCK_HOST, CONF_PORT: MOCK_PORT},
        unique_id=MOCK_HOST,
        version=2,
    )
    mock_entry.add_to_hass(hass)
    return mock_entry


async def setup_platform(
    hass: HomeAssistant, platform: str, mock_entry: MockConfigEntry | None = None
) -> MockConfigEntry:
    """Set up the Freebox platform."""
    if mock_entry is None:
        mock_entry = add_mock_entry(hass)

    with patch("homeassistant.components.freebox.PLATFORMS", [platform]):
        assert await hass.config_entries.async_setup(mock_entry.entry_id)
    await hass.async_block_till_done()

    return mock_entry
