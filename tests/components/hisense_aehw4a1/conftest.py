"""Common fixtures for the Hisense AEH-W4A1 tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.hisense_aehw4a1.const import DOMAIN

DEVICE = "1.2.3.4"


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(domain=DOMAIN)


@pytest.fixture
def device_status() -> dict[str, str]:
    """Return the status of a device that is on, heating, with no preset."""
    return {
        "run_status": "1",
        "temperature_Fahrenheit": "0",
        "indoor_temperature_status": "00010110",
        "mode_status": "0001",
        "wind_status": "00000001",
        "up_down": "0",
        "left_right": "0",
        "indoor_temperature_setting": "00011000",
        "efficient": "0",
        "low_electricity": "0",
        "sleep_status": "0000000",
    }


@pytest.fixture
def mock_aehw4a1(device_status: dict[str, str]) -> Generator[AsyncMock]:
    """Mock the AEH-W4A1 client used by the climate platform."""
    with patch(
        "homeassistant.components.hisense_aehw4a1.climate.AehW4a1", autospec=True
    ) as mock_client:
        client = mock_client.return_value
        client.discovery.return_value = [DEVICE]
        client.command.side_effect = lambda command: (
            device_status if command == "status_102_0" else None
        )
        yield client
