"""Flume test fixtures."""

from collections.abc import Generator
from unittest.mock import MagicMock, patch

from pyflumeng import Device
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.flume.const import DOMAIN
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant

USER_ID = "test-user-id"
TOKEN = {"access_token": "access", "refresh_token": "refresh"}
CREDENTIALS = {
    CONF_USERNAME: "test-username",
    CONF_PASSWORD: "test-password",
    CONF_CLIENT_ID: "client_id",
    CONF_CLIENT_SECRET: "client_secret",
}
BRIDGE_DEVICE = {
    "id": "5678",
    "type": 1,  # Bridge
    "location": {
        "name": "Bridge Location",
    },
    "name": "Flume Bridge",
    "connected": True,
}
SENSOR_DEVICE = {
    "id": "1234",
    "type": 2,  # Sensor
    "location": {
        "name": "Sensor Location",
        "tz": "America/New_York",
    },
    "name": "Flume Sensor",
    "connected": True,
}
NOTIFICATION = {
    "id": 111111,
    "device_id": "6248148189204194987",
    "user_id": USER_ID,
    "type": 1,
    "message": (
        "Low Flow Leak triggered at Home."
        " Water has been running for 2 hours"
        " averaging 0.43 gallons every minute."
    ),
    "created_datetime": "2020-01-15T16:33:39.000Z",
    "title": "Potential Leak Detected!",
    "read": True,
    "extra": {
        "query": {
            "request_id": "SYSTEM_TRIGGERED_USAGE_ALERT",
            "since_datetime": "2020-01-15 06:33:59",
            "until_datetime": "2020-01-15 08:33:59",
            "tz": "America/Los_Angeles",
            "bucket": "MIN",
            "raw": False,
            "group_multiplier": 2,
            "device_id": ["6248148189204194987"],
        }
    },
    "event_rule": "Low Flow Leak",
}


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Create an existing Flume account."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="test-username",
        unique_id="test-username",
        minor_version=2,
        data={**CREDENTIALS, CONF_TOKEN: TOKEN},
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def battery_level() -> str | None:
    """Return the reported sensor battery level."""
    return "high"


@pytest.fixture(autouse=True)
def mock_auth() -> Generator[MagicMock]:
    """Mock the PyFlumeNG login."""
    with patch(
        "homeassistant.components.flume.util.AsyncPersonalAuth", autospec=True
    ) as auth:
        auth.return_value.token = TOKEN
        yield auth


@pytest.fixture(autouse=True)
def mock_client(battery_level: str | None) -> Generator[MagicMock]:
    """Provide the same Flume devices for setup and config flows."""
    with (
        patch(
            "homeassistant.components.flume.AsyncFlumeClient", autospec=True
        ) as client,
        patch("homeassistant.components.flume.config_flow.AsyncFlumeClient", client),
    ):
        api = client.return_value
        api.list_devices.return_value = [
            Device(BRIDGE_DEVICE),
            Device(SENSOR_DEVICE, battery_level=battery_level),
        ]
        api.list_notifications.return_value = []
        yield api
