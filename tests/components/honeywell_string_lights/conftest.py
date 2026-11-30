"""Common fixtures for the Honeywell String Lights tests."""

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.radio_frequency.common import (
    MockRadioFrequencyEntity,
)

from homeassistant.components.honeywell_string_lights.const import (
    CONF_TRANSMITTER,
    DOMAIN,
)
from homeassistant.core import HomeAssistant

TRANSMITTER_ENTITY_ID = "radio_frequency.test_rf_transmitter"


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mock config entry for Honeywell String Lights."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Honeywell String Lights",
        data={CONF_TRANSMITTER: TRANSMITTER_ENTITY_ID},
        minor_version=2,
    )


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_rf_entity: MockRadioFrequencyEntity,
) -> MockConfigEntry:
    """Set up the Honeywell String Lights integration."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry
