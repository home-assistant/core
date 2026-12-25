"""Define pytest.fixtures available for all tests."""

from collections.abc import Generator
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.ezviz import (
    ATTR_TYPE_CAMERA,
    ATTR_TYPE_CLOUD,
    CONF_RFSESSION_ID,
    CONF_SESSION_ID,
    DOMAIN,
)
from homeassistant.const import CONF_PASSWORD, CONF_TYPE, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up a config entry."""
    with patch(
        "homeassistant.components.ezviz.async_setup_entry", return_value=None
    ) as setup_entry_mock:
        yield setup_entry_mock


@pytest.fixture(autouse=True)
def mock_ffmpeg(hass: HomeAssistant) -> None:
    """Mock ffmpeg is loaded."""
    hass.config.components.add("ffmpeg")


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="test-username",
        title="test-username",
        data={
            CONF_SESSION_ID: "test-username",
            CONF_RFSESSION_ID: "test-password",
            CONF_URL: "apiieu.ezvizlife.com",
            CONF_TYPE: ATTR_TYPE_CLOUD,
        },
    )


@pytest.fixture
def mock_camera_config_entry() -> MockConfigEntry:
    """Return the default mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="C666666",
        title="Camera 1",
        data={
            CONF_TYPE: ATTR_TYPE_CAMERA,
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
        },
    )


@pytest.fixture
def mock_ezviz_client_class() -> Generator[MagicMock]:
    """Mock the EzvizAPI class for easier testing."""
    with (
        patch(
            "homeassistant.components.ezviz.EzvizClient", autospec=True
        ) as mock_ezviz,
        patch("homeassistant.components.ezviz.config_flow.EzvizClient", new=mock_ezviz),
    ):
        instance = mock_ezviz.return_value

        instance.login.return_value = {
            "session_id": "fake_token",
            "rf_session_id": "fake_rf_token",
            "api_url": "apiieu.ezvizlife.com",
        }
        instance.get_detection_sensibility.return_value = True

        yield mock_ezviz


@pytest.fixture
def mock_ezviz_client(mock_ezviz_client_class: MagicMock) -> AsyncMock:
    """Mock the EzvizAPI for easier testing."""
    return mock_ezviz_client_class.return_value


@pytest.fixture
def mock_test_rtsp_auth() -> Generator[MagicMock]:
    """Mock the EzvizApi for easier testing."""
    with (
        patch(
            "homeassistant.components.ezviz.config_flow.TestRTSPAuth"
        ) as mock_ezviz_test_rtsp,
    ):
        instance = mock_ezviz_test_rtsp.return_value

        instance.main.return_value = True

        yield instance


LAN_SERVICES = {"rtsp": 1, "upnp": 1, "web": 1, "hiksdk": 1}


def lan_services_state(services: dict[str, int]) -> SimpleNamespace:
    """Return a parsed servicesSwitch state."""
    return SimpleNamespace(
        rtsp=services["rtsp"], raw={"servicesSwitch": dict(services)}
    )


def lan_write_response(status_code: int) -> SimpleNamespace:
    """Return the camera's reply to a servicesSwitch write (1 means accepted)."""
    return SimpleNamespace(
        succeeded=True, output=json.dumps({"statusCode": status_code}).encode()
    )


@pytest.fixture(autouse=True)
def mock_lan_client() -> Generator[MagicMock]:
    """Mock the camera's local command-port client so no test reaches the LAN."""
    with patch(
        "homeassistant.components.ezviz.switch.HcNetSdkPurePythonClient"
    ) as client_cls:
        client = client_cls.return_value
        client.services_switch_state.return_value = lan_services_state(LAN_SERVICES)
        client.services_switch_set.return_value = lan_write_response(1)
        yield client
