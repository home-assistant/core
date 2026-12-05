"""Fixtures for the tq_energymanager tests."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.tq_energymanager.const import CONF_SERIALNUMBER, DOMAIN
from homeassistant.const import CONF_HOST, CONF_PASSWORD

MOCK_DATA = {
    CONF_HOST: "192.168.1.10",
    CONF_SERIALNUMBER: "12345678",
    CONF_PASSWORD: "secret",
}

MOCK_MEASUREMENTS = {
    "active_power_purchase": 123.4,
    "active_energy_purchase": 5000.0,
    "active_power_feedin": 0.0,
    "active_energy_feedin": 250.5,
    "supply_frequency": 50.01,
}


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Energy Manager 300",
        data=MOCK_DATA,
        unique_id=MOCK_DATA[CONF_SERIALNUMBER],
    )


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Mock the library client in the coordinator and the config flow."""
    with (
        patch(
            "homeassistant.components.tq_energymanager.coordinator.TqEnergyManagerJsonClient",
            autospec=True,
        ) as mock_class,
        patch(
            "homeassistant.components.tq_energymanager.config_flow.TqEnergyManagerJsonClient",
            new=mock_class,
        ),
    ):
        client = mock_class.return_value
        client.login.return_value = True
        client.fetch_data.return_value = dict(MOCK_MEASUREMENTS)
        yield client
