"""Fixtures for the VARTA tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_array_fixture
from pyvartapulseneo import ModbusData, decode

from homeassistant.components.varta.const import DOMAIN
from homeassistant.const import CONF_HOST

HOST = "192.0.2.10"
SERIAL = "123456789"


def modbus_data() -> ModbusData:
    """Decode the registers of a real battery in standby."""
    return decode(load_json_array_fixture("registers.json", DOMAIN), 0)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.varta.async_setup_entry", return_value=None
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="VARTA pulse neo",
        data={CONF_HOST: HOST},
        unique_id=SERIAL,
    )


@pytest.fixture
def mock_varta_client() -> Generator[AsyncMock]:
    """Mock the Modbus client."""
    with (
        patch(
            "homeassistant.components.varta.coordinator.ModbusClient", autospec=True
        ) as mock_client,
        patch(
            "homeassistant.components.varta.config_flow.ModbusClient", new=mock_client
        ),
    ):
        client = mock_client.return_value
        client.read.return_value = modbus_data()
        yield client
