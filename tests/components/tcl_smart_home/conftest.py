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
from homeassistant.core import HomeAssistant

TEST_DEVICE_ID = "tcl-device-1"
TEST_PRODUCT_KEY = "1112010010N"

TEST_DEVICE = {
    "deviceId": TEST_DEVICE_ID,
    "productKey": TEST_PRODUCT_KEY,
    "nickName": "Living room AC",
    "category": "air_conditioner",
}

TEST_MODEL = {
    "productKey": "1112010010N",
    "properties": [
        {
            "identifier": "powerSwitch",
            "accessMode": "rw",
            "dataType": {
                "mappingType": "bool",
                "specs": {"0": "关闭", "1": "开启"},
                "type": "bool",
            },
        },
        {
            "identifier": "workMode",
            "accessMode": "rw",
            "dataType": {
                "mappingType": "enum",
                "specs": {
                    "0": "自动",
                    "1": "制冷",
                    "2": "除湿",
                    "3": "送风",
                    "4": "制热",
                },
                "type": "enum",
            },
        },
        {
            "identifier": "targetTemperature",
            "accessMode": "rw",
            "dataType": {
                "mappingType": "int32_100",
                "specs": {
                    "max": "31",
                    "min": "16",
                    "step": "0.5",
                    "unit": "°C",
                    "unitName": "摄氏度",
                },
                "type": "double",
            },
        },
        {
            "identifier": "currentTemperature",
            "accessMode": "r",
            "dataType": {"type": "double", "specs": {"unit": "°C"}},
        },
    ],
}

TEST_STATUS = {
    "powerSwitch": 1,
    "workMode": "1",
    "targetTemperature": 24,
    "currentTemperature": 26,
}


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Override async_setup_entry."""
    with patch(
        "homeassistant.components.tcl_smart_home.async_setup_entry",
        return_value=None,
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
    api.async_get_devices = AsyncMock(return_value=[TEST_DEVICE])
    api.async_get_status = AsyncMock(return_value=dict(TEST_STATUS))
    api.async_get_model = AsyncMock(return_value=dict(TEST_MODEL))
    api.async_control = AsyncMock(return_value={})
    api.access_token = "access-token"
    api.refresh_token = "refresh-token"
    api.token_expires = 9999999999999
    api.tokens_changed = False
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


@pytest.fixture
async def mock_loaded_entry(
    hass: HomeAssistant,
    mock_api: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> MockConfigEntry:
    """Set up a loaded TCL Smart Home config entry with one AC."""
    mock_config_entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.tcl_smart_home.create_api",
            return_value=mock_api,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.async_setup_qr_frontend",
            new_callable=AsyncMock,
        ),
        patch(
            "homeassistant.components.tcl_smart_home.application_secret",
            return_value="test-secret",
        ),
    ):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()
    return mock_config_entry
