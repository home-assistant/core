"""Common fixtures for TCL Smart Home tests."""

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.tcl_smart_home.const import (
    CONF_ACCESS_TOKEN,
    CONF_COUNTRY_CODE,
    CONF_REFRESH_TOKEN,
    CONF_TOKEN_EXPIRES,
    DOMAIN,
)


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.tcl_smart_home.async_setup_entry",
        return_value=True,
    ) as mock_setup:
        yield mock_setup


@pytest.fixture
def mock_api() -> MagicMock:
    """Mock tcl_iot_cloud API client."""
    api = MagicMock()
    api.async_get_qr = AsyncMock(
        return_value={
            "code": "test-qr",
            "image_url": "https://cn.account.tcl.com/qr.png",
        }
    )
    api.async_try_authorize_qr = AsyncMock(return_value=True)
    api.async_get_devices = AsyncMock(return_value=[])
    api.access_token = "access-token"
    api.refresh_token = "refresh-token"
    api.token_expires = 9999999999999
    return api


@pytest.fixture
def mock_create_api(mock_api: MagicMock) -> Generator[MagicMock]:
    """Patch create_api to return mock_api."""
    with patch(
        "homeassistant.components.tcl_smart_home.config_flow.create_api",
        return_value=mock_api,
    ) as mock_create:
        yield mock_create


@pytest.fixture
def mock_qr_frontend() -> Generator[AsyncMock]:
    """Skip custom QR frontend registration during config flow tests."""
    with patch(
        "homeassistant.components.tcl_smart_home.config_flow.async_setup_qr_frontend",
        new_callable=AsyncMock,
    ) as mock_setup:
        yield mock_setup


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a mocked config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="TCL Smart Home (CN)",
        unique_id=f"{DOMAIN}_cn",
        data={
            CONF_COUNTRY_CODE: "CN",
            CONF_ACCESS_TOKEN: "access-token",
            CONF_REFRESH_TOKEN: "refresh-token",
            CONF_TOKEN_EXPIRES: 9999999999999,
        },
    )
