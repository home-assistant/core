"""Flume test fixtures."""

from http import HTTPStatus
from pathlib import Path
import time

import jwt
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.components.flume.const import DOMAIN
from homeassistant.const import (
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_PASSWORD,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant

USER_ID = "test-user-id"
REFRESH_TOKEN = "refresh-token"
TOKEN_URL = "https://api.flumewater.com/oauth/token"
DEVICE_LIST_URL = (
    "https://api.flumewater.com/users/test-user-id/devices?user=true&location=true"
)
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
DEVICE_LIST = [BRIDGE_DEVICE, SENSOR_DEVICE]
NOTIFICATIONS_URL = "https://api.flumewater.com/users/test-user-id/notifications?limit=50&offset=0&sort_direction=DESC"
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

NOTIFICATIONS_LIST = [NOTIFICATION]


@pytest.fixture(name="config_entry")
def config_entry_fixture(hass: HomeAssistant) -> MockConfigEntry:
    """Fixture to create a config entry."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        title="test-username",
        unique_id="test-username",
        data={
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_CLIENT_ID: "client_id",
            CONF_CLIENT_SECRET: "client_secret",
        },
    )
    config_entry.add_to_hass(hass)
    return config_entry


TOKEN_SIGNING_KEY = "flume-test-token-signing-key-0123"


def encode_access_token(*, expires_in: int = 12 * 3600) -> str:
    """Encode the payload of the access token."""
    payload = {
        "user_id": USER_ID,
        "exp": int(time.time() + expires_in),
    }
    return jwt.encode(payload, key=TOKEN_SIGNING_KEY)


@pytest.fixture(autouse=True)
def token_directory(hass: HomeAssistant, tmp_path: Path) -> None:
    """Isolate saved Flume tokens for each test."""
    hass.config.config_dir = str(tmp_path)


def mock_login(aioclient_mock: AiohttpClientMocker) -> None:
    """Return a fresh login after resetting the HTTP mocks."""
    aioclient_mock.post(
        TOKEN_URL,
        json={
            "data": [
                {"refresh_token": REFRESH_TOKEN, "access_token": encode_access_token()}
            ]
        },
    )


def calls_to(mock: AiohttpClientMocker, url: str) -> list[tuple]:
    """Select requests for one endpoint from the shared session."""
    return [call for call in mock.mock_calls if call[1].path == URL(url).path]


def sequence(*responses: dict):
    """Reply in order, repeating the last response for subsequent requests."""
    remaining = list(responses)

    async def respond(method: str, url: URL, data: object) -> AiohttpClientMockResponse:
        response = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return AiohttpClientMockResponse(method, url, **response)

    return respond


@pytest.fixture(name="access_token")
def access_token_fixture(aioclient_mock: AiohttpClientMocker) -> None:
    """Fixture to setup the access token."""
    mock_login(aioclient_mock)


@pytest.fixture(name="battery_level")
def battery_level_fixture() -> str | None:
    """Fixture for the battery level reported by the sensor device.

    `None` omits the key entirely, as bridge devices do.
    """
    return "high"


@pytest.fixture(name="device_list")
def device_list_fixture(
    aioclient_mock: AiohttpClientMocker, battery_level: str | None
) -> None:
    """Fixture to setup the device list API response access token."""
    sensor_device = SENSOR_DEVICE.copy()
    if battery_level is not None:
        sensor_device["battery_level"] = battery_level
    aioclient_mock.request(
        "GET",
        DEVICE_LIST_URL,
        status=HTTPStatus.OK,
        json={
            "data": [BRIDGE_DEVICE, sensor_device],
        },
    )


@pytest.fixture(name="device_list_timeout")
def device_list_timeout_fixture(aioclient_mock: AiohttpClientMocker) -> None:
    """Fixture to test a timeout when connecting to the device list url."""
    aioclient_mock.request(
        "GET",
        DEVICE_LIST_URL,
        exc=TimeoutError(),
    )


@pytest.fixture(name="device_list_unauthorized")
def device_list_unauthorized_fixture(aioclient_mock: AiohttpClientMocker) -> None:
    """Fixture to test an authorized error from the device list url."""
    aioclient_mock.request(
        "GET",
        DEVICE_LIST_URL,
        status=HTTPStatus.UNAUTHORIZED,
        json={},
    )


@pytest.fixture(name="notifications_list")
def notifications_list_fixture(aioclient_mock: AiohttpClientMocker) -> None:
    """Fixture to setup the device list API response access token."""
    aioclient_mock.request(
        "GET",
        NOTIFICATIONS_URL,
        status=HTTPStatus.OK,
        json={
            "data": NOTIFICATIONS_LIST,
        },
    )
