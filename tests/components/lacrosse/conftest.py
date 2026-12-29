"""Fixtures for LaCrosse integration tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.lacrosse.const import CONF_SENSOR_NAME, DOMAIN
from homeassistant.core import HomeAssistant

ENTRY_DATA = {
    "device": "/dev/ttyUSB0",
    "baud": 57600,
    "datarate": 57600,
    "frequency": 868300,
    "led": True,
    "toggle_interval": 5,
    "toggle_mask": 255,
}


@pytest.fixture
def mock_sensors() -> dict[str, dict[str, str | int]]:
    """Return configured sensor records."""
    return {
        "sensor_1": {"id": 1, CONF_SENSOR_NAME: "Outdoor"},
        "sensor_2": {"id": 2, CONF_SENSOR_NAME: "LaCrosse sensor 2"},
    }


@pytest.fixture
def mock_config_entry(
    mock_sensors: dict[str, dict[str, str | int]],
) -> MockConfigEntry:
    """Return a receiver with configured sensors."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={**ENTRY_DATA, "sensors": mock_sensors},
        unique_id="/dev/ttyUSB0",
    )


@pytest.fixture
def config_entry(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> MockConfigEntry:
    """Add the receiver to Home Assistant."""
    mock_config_entry.add_to_hass(hass)
    return mock_config_entry


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Prevent config entry setup during config flow tests."""
    with patch(
        "homeassistant.components.lacrosse.async_setup_entry", return_value=None
    ) as mock:
        yield mock


@pytest.fixture
def mock_lacrosse() -> Generator[MagicMock]:
    """Mock the LaCrosse receiver constructor."""
    with patch("homeassistant.components.lacrosse.pylacrosse.LaCrosse") as mock:
        yield mock


@pytest.fixture
def mock_usb_serial_by_id() -> Generator[MagicMock]:
    """Mock resolving a USB serial device by ID."""
    with patch(
        "homeassistant.components.lacrosse.config_flow.usb.get_serial_by_id",
        side_effect=lambda device: device,
    ) as mock:
        yield mock
