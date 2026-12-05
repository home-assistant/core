"""Fixtures for the WAVIoT HOME tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

from aiowaviot_home import WaviotDevice, WaviotTokens
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.waviot_home.const import (
    CONF_JWT,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME

USERNAME = "user@example.com"
PASSWORD = "secret"

DEVICES = [
    {"modem_id": 1001, "hw_type": "phobosL_wa_stm"},
    {"modem_id": 1002, "hw_type": "phobos3L_wa_nvt_stm"},
    {"modem_id": 1003, "hw_type": "wbox_nvt_wa_stm"},
    {"modem_id": 1004, "hw_type": "wallhub_wa"},
    {"modem_id": 1005, "hw_type": "ladoga_wa"},
    {"modem_id": 1006, "hw_type": "aqua_wa"},
]


def _statuses() -> dict[str, dict]:
    return {
        "1001": {
            "meter": 1234.5,
            "voltage": 230.1,
            "amperage": 1.5,
            "power": 345.0,
        },
        "1002": {
            "meter": 4321.0,
            "voltage": 231.0,
            "voltage_b": 232.0,
            "voltage_c": 233.0,
            "amperage": 1.0,
            "amperage_b": 2.0,
            "amperage_c": 3.0,
            "power": 100.0,
            "power_b": 200.0,
            "power_c": 300.0,
        },
        "1003": {"state": 4, "power": 7.2, "meter": 3.5},
        "1004": {"temperature": 21.5, "humidity": 45.0},
        "1005": {"voltage": 3.1},
    }


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a config entry of a WAVIoT HOME account."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=USERNAME,
        unique_id=USERNAME,
        data={
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_JWT: "jwt",
            CONF_REFRESH_TOKEN: "refresh",
        },
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.waviot_home.async_setup_entry", return_value=None
    ) as mock_setup:
        yield mock_setup


@pytest.fixture
def mock_client() -> Generator[MagicMock]:
    """Mock the cloud client used by the config flow."""
    with patch(
        "homeassistant.components.waviot_home.config_flow.WaviotClient", autospec=True
    ) as mock_cls:
        client = mock_cls.return_value
        client.authorize.return_value = WaviotTokens(jwt="jwt", refresh="refresh")
        yield client


@pytest.fixture
def mock_account_cls() -> Generator[MagicMock]:
    """Mock the account class used by the integration."""
    with (
        patch(
            "homeassistant.components.waviot_home.WaviotAccount", autospec=True
        ) as mock_cls,
        patch("homeassistant.components.waviot_home.WaviotClient"),
    ):
        account = mock_cls.return_value
        account.async_get_devices.return_value = [
            device
            for raw in DEVICES
            if (device := WaviotDevice.from_api(raw)) is not None
        ]
        account.async_get_statuses.return_value = _statuses()
        yield mock_cls


@pytest.fixture
def mock_account(mock_account_cls: MagicMock) -> MagicMock:
    """Return the mocked account instance."""
    return mock_account_cls.return_value
