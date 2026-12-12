"""Provide common fixtures for the YoLink integration tests."""

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture
from yolink.auth_mgr import YoLinkAuthMgr
from yolink.cloud_client import YoLinkCloudClinet
from yolink.config import config as yolink_config

from homeassistant.components.application_credentials import (
    DOMAIN as APPLICATION_CREDENTIALS_DOMAIN,
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.yolink.api import ConfigEntryAuth, YoLinkHomeInfo
from homeassistant.components.yolink.const import (
    AUTH_TYPE_OAUTH,
    AUTH_TYPE_UAC,
    CONF_AUTH_TYPE,
    CONF_HOME_ID,
    CONF_SECRET_KEY,
    CONF_UAID,
    DOMAIN,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

CLIENT_ID = "12345"
CLIENT_SECRET = "6789"

TEST_UAID = "test-uaid-12345"
TEST_SECRET_KEY = "test-secret-key-6789"
TEST_HOME_ID = "home_12345"
TEST_HOME_NAME = "My Test Home"


@pytest.fixture(autouse=True)
def disable_yolink_development_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the cloud endpoint for YoLink tests."""
    monkeypatch.setattr(yolink_config, "dev_enable", False)


def build_yolink_home(_auth_mgr: YoLinkAuthMgr) -> AsyncMock:
    """Return a mocked YoLink home instance."""
    return AsyncMock(spec=YoLinkCloudClinet)


@pytest.fixture
def water_meter_report() -> dict[str, Any]:
    """Return a redacted YS5018 water meter report."""
    return load_json_object_fixture("ys5018_report.json", DOMAIN)


@pytest.fixture
async def setup_credentials(hass: HomeAssistant) -> None:
    """Fixture to setup credentials."""
    assert await async_setup_component(hass, APPLICATION_CREDENTIALS_DOMAIN, {})
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential(CLIENT_ID, CLIENT_SECRET),
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up a config entry."""
    with patch(
        "homeassistant.components.yolink.async_setup_entry", return_value=None
    ) as mock_setup:
        yield mock_setup


@pytest.fixture(name="mock_auth_manager")
def mock_auth_manager() -> Generator[MagicMock]:
    """Mock the authentication manager."""
    with patch(
        "homeassistant.components.yolink.api.ConfigEntryAuth", autospec=True
    ) as mock_auth:
        mock_auth.return_value = MagicMock(spec=ConfigEntryAuth)
        yield mock_auth


@pytest.fixture(name="mock_uac_auth_mgr")
def mock_uac_auth_mgr() -> Generator[MagicMock]:
    """Mock the UAC authentication manager."""
    with (
        patch(
            "homeassistant.components.yolink.YoLinkUACAuthMgr", autospec=True
        ) as mock_auth,
        patch(
            "homeassistant.components.yolink.config_flow.YoLinkUACAuthMgr",
            new=mock_auth,
        ),
    ):
        yield mock_auth


@pytest.fixture(name="mock_yolink_home")
def mock_yolink_home() -> Generator[AsyncMock]:
    """Mock YoLink home instance."""
    with patch(
        "homeassistant.components.yolink.YoLinkCloudClinet", autospec=True
    ) as mock_home:
        mock_home.return_value = AsyncMock(spec=YoLinkCloudClinet)
        yield mock_home


@pytest.fixture(name="mock_access_token_auth_mgr")
def mock_access_token_auth_mgr() -> Generator[MagicMock]:
    """Mock the access token authentication manager."""
    with patch(
        "homeassistant.components.yolink.config_flow.YoLinkAccessTokenAuthMgr",
        autospec=True,
    ) as mock_auth:
        yield mock_auth


@pytest.fixture(name="mock_get_home_info")
def mock_get_home_info() -> Generator[AsyncMock]:
    """Mock the home information lookup."""
    with (
        patch(
            "homeassistant.components.yolink.api.async_get_home_info",
            autospec=True,
            return_value=YoLinkHomeInfo(id=TEST_HOME_ID, name=TEST_HOME_NAME),
        ) as mock_info,
        patch(
            "homeassistant.components.yolink.config_flow.async_get_home_info",
            new=mock_info,
        ),
    ):
        yield mock_info


@pytest.fixture
def mock_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Mock an OAuth2 config entry for YoLink."""
    config_entry = MockConfigEntry(
        unique_id=DOMAIN,
        domain=DOMAIN,
        title="yolink",
        version=2,
        data={
            CONF_AUTH_TYPE: AUTH_TYPE_OAUTH,
            "auth_implementation": DOMAIN,
            "token": {
                "refresh_token": "mock-refresh-token",
                "access_token": "mock-access-token",
                "type": "Bearer",
                "expires_in": 60,
                "scope": "create",
            },
            CONF_HOME_ID: TEST_HOME_ID,
        },
        options={},
    )
    config_entry.add_to_hass(hass)
    return config_entry


@pytest.fixture
def mock_uac_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Mock a UAC config entry for YoLink."""
    config_entry = MockConfigEntry(
        unique_id=TEST_HOME_ID,
        domain=DOMAIN,
        title=TEST_HOME_NAME,
        version=2,
        data={
            CONF_AUTH_TYPE: AUTH_TYPE_UAC,
            CONF_UAID: TEST_UAID,
            CONF_SECRET_KEY: TEST_SECRET_KEY,
            CONF_HOME_ID: TEST_HOME_ID,
        },
        options={},
    )
    config_entry.add_to_hass(hass)
    return config_entry
