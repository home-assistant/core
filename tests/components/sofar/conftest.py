"""Fixtures for the Sofar integration tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

from modbus_connection.mock import MockModbusConnection
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.sofar.const import DOMAIN
from homeassistant.core import HomeAssistant

from . import (
    MOCK_ENTRY_DATA,
    MOCK_LEGACY_ENTRY_DATA,
    MOCK_LEGACY_MODEL,
    MOCK_LEGACY_SERIAL,
    MOCK_MODEL,
    MOCK_SERIAL,
    seed_legacy_inverter,
    seed_pv_inverter,
)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.sofar.async_setup_entry",
        new_callable=AsyncMock,
        return_value=None,
    ) as mock_setup_entry:
        yield mock_setup_entry


@pytest.fixture
def mock_connection() -> MockModbusConnection:
    """A fake Modbus TCP connection seeded as a PV-only Sofar inverter."""
    connection = MockModbusConnection()
    seed_pv_inverter(connection.for_unit(1))
    return connection


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Mock a Sofar config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_SERIAL,
        data=MOCK_ENTRY_DATA,
        title=MOCK_MODEL,
    )


@pytest.fixture
def mock_get_unit(mock_connection: MockModbusConnection) -> Generator[MagicMock]:
    """Hand out units on the mock connection when the entry sets up."""
    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: mock_connection.for_unit(
            unit_id
        ),
    ) as mock_get_unit:
        yield mock_get_unit


@pytest.fixture
async def init_integration(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_get_unit: MagicMock,
) -> MockConfigEntry:
    """Set up the Sofar integration for testing."""
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return mock_config_entry


@pytest.fixture
def mock_legacy_connection() -> MockModbusConnection:
    """A fake Modbus connection seeded as an older-generation KTL-X."""
    connection = MockModbusConnection()
    seed_legacy_inverter(connection.for_unit(1))
    return connection


@pytest.fixture
def mock_legacy_config_entry() -> MockConfigEntry:
    """Mock a config entry for an older-generation inverter."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=MOCK_LEGACY_SERIAL,
        data=MOCK_LEGACY_ENTRY_DATA,
        title=MOCK_LEGACY_MODEL,
    )


@pytest.fixture
async def init_legacy_integration(
    hass: HomeAssistant,
    mock_legacy_config_entry: MockConfigEntry,
    mock_legacy_connection: MockModbusConnection,
) -> MockConfigEntry:
    """Set up the Sofar integration for an older-generation inverter."""
    with patch(
        "homeassistant.components.sofar.async_get_unit",
        side_effect=lambda hass, entry, params, unit_id: (
            mock_legacy_connection.for_unit(unit_id)
        ),
    ):
        mock_legacy_config_entry.add_to_hass(hass)
        await hass.config_entries.async_setup(mock_legacy_config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    return mock_legacy_config_entry
