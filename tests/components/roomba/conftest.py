"""Fixtures for the Roomba tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from roombapy import RoombaClient

from homeassistant.components.roomba.const import CONF_BLID, DOMAIN
from homeassistant.const import CONF_HOST, CONF_PASSWORD


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_HOST: "192.168.0.30",
            CONF_BLID: "blid123",
            CONF_PASSWORD: "pass123",
        },
        unique_id="blid123",
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up a config entry."""
    with patch(
        "homeassistant.components.roomba.async_setup_entry", return_value=None
    ) as mock_setup:
        yield mock_setup


@pytest.fixture
def mock_roomba() -> Generator[AsyncMock]:
    """Build a fixture for the 17Track API."""
    mock_roomba = AsyncMock(spec=RoombaClient, autospec=True)
    mock_roomba.master_state = {
        "state": {
            "reported": {
                "cap": {"pose": 1},
                "cleanMissionStatus": {"cycle": "none", "phase": "charge"},
                "pose": {"point": {"x": 1, "y": 2}, "theta": 90},
                "dock": {"tankLvl": 99},
                "hwPartsRev": {
                    "navSerialNo": "12345",
                    "wlan0HwAddr": "AA:BB:CC:DD:EE:FF",
                },
                "sku": "980",
                "name": "Test Roomba",
                "softwareVer": "3.2.1",
                "hardwareRev": "1.0",
                "bin": {"present": True, "full": False},
                "signal": {"rssi": -47, "snr": 21, "noise": -68},
            }
        }
    }
    mock_roomba.connected = True
    mock_roomba.current_state = "Charging"
    mock_roomba.error_code = 0
    mock_roomba.error_message = None

    with patch(
        "homeassistant.components.roomba.RoombaClient",
        return_value=mock_roomba,
    ):
        yield mock_roomba


@pytest.fixture
def mock_cloud_client() -> Generator[MagicMock]:
    """Mock the Roomba cloud client."""
    with patch(
        "homeassistant.components.roomba.config_flow.RoombaCloudClient",
        autospec=True,
    ) as mock_client:
        client = mock_client.return_value
        client.__aenter__.return_value = client
        client.robots.return_value = []
        yield mock_client
