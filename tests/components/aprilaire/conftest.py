"""Fixtures for Aprilaire tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

from pyaprilaire.const import Attribute
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.aprilaire.const import DOMAIN
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="12:34:56:78:90:ab",
        data={CONF_HOST: "localhost", CONF_PORT: 7000},
        minor_version=2,
    )


@pytest.fixture
def mock_client() -> Generator[AsyncMock]:
    """Return a mocked client for a thermostat with every entity platform."""
    client = AsyncMock()
    client.stop_listen = MagicMock()
    client.data = {
        Attribute.MAC_ADDRESS: "12:34:56:78:90:ab",
        Attribute.NAME: "Aprilaire",
        Attribute.CONNECTED: True,
        Attribute.THERMOSTAT_MODES: 3,
        Attribute.MODE: 2,
        Attribute.FAN_MODE: 2,
        Attribute.HEAT_SETPOINT: 20,
        Attribute.COOL_SETPOINT: 25,
        Attribute.HOLD: 1,
        Attribute.AWAY_AVAILABLE: 1,
        Attribute.HUMIDIFICATION_AVAILABLE: 2,
        Attribute.HUMIDIFICATION_SETPOINT: 30,
        Attribute.AIR_CLEANING_AVAILABLE: 1,
        Attribute.AIR_CLEANING_MODE: 0,
        Attribute.AIR_CLEANING_EVENT: 0,
        Attribute.INDOOR_TEMPERATURE_CONTROLLING_SENSOR_STATUS: 0,
    }
    with patch(
        "homeassistant.components.aprilaire.coordinator.pyaprilaire.client.AprilaireClient",
        return_value=client,
    ):
        yield client


@pytest.fixture
async def init_integration(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry, mock_client: AsyncMock
) -> MockConfigEntry:
    """Set up the integration."""
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    return mock_config_entry
