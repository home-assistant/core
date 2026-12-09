"""Test helpers for Hisense ConnectLife."""

from __future__ import annotations

from collections.abc import Generator
import time
from unittest.mock import AsyncMock, MagicMock, patch

from connectlife_cloud import CLIENT_ID, CLIENT_SECRET, DeviceInfo
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.application_credentials import (
    DOMAIN as APPLICATION_CREDENTIALS_DOMAIN,
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.hisense_connectlife.const import DOMAIN, StatusKey
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.setup import async_setup_component

from .const import DEVICE_ID, PUID, UNIQUE_ID


@pytest.fixture
def expires_at() -> float:
    """OAuth token expiration time."""
    return time.time() + 3600


@pytest.fixture
def unique_id() -> str:
    """Account unique ID."""
    return UNIQUE_ID


@pytest.fixture
def access_token(hass: HomeAssistant, unique_id: str) -> str:
    """JWT access token with a stable subject."""
    return config_entry_oauth2_flow._encode_jwt(hass, {"sub": unique_id})


@pytest.fixture
def mock_config_entry(
    expires_at: float, access_token: str, unique_id: str
) -> MockConfigEntry:
    """Mock config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=unique_id,
        title="Hisense ConnectLife",
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": access_token,
                "refresh_token": "mock-refresh-token",
                "token_type": "Bearer",
                "expires_in": 86399,
                "expires_at": expires_at,
            },
        },
    )


@pytest.fixture(autouse=True)
async def setup_credentials(hass: HomeAssistant) -> None:
    """Set up application credentials."""
    assert await async_setup_component(hass, APPLICATION_CREDENTIALS_DOMAIN, {})
    await async_import_client_credential(
        hass,
        DOMAIN,
        ClientCredential(CLIENT_ID, CLIENT_SECRET),
        DOMAIN,
    )


@pytest.fixture
def mock_device() -> MagicMock:
    """Mock a ConnectLife device."""
    device = MagicMock(spec=DeviceInfo)
    device.device_id = DEVICE_ID
    device.puid = PUID
    device.name = "Test AC"
    device.type_code = "009"
    device.feature_code = "199"
    device.type_name = "Air Conditioner"
    device.feature_name = "Standard"
    device.is_online = True
    device.is_supported = MagicMock(return_value=True)
    device.status = {
        StatusKey.POWER: "1",
        StatusKey.MODE: "0",
        StatusKey.TEMPERATURE: "25",
        StatusKey.TARGET_TEMP: "24",
        StatusKey.FAN_SPEED: "0",
        StatusKey.SWING: "0",
    }
    device.get_status_value = device.status.get
    device.get_device_type = MagicMock(
        return_value=MagicMock(type_code="009", feature_code="199")
    )
    device.to_dict = MagicMock(
        return_value={
            "deviceId": DEVICE_ID,
            "puid": PUID,
            "deviceNickName": "Test AC",
            "deviceTypeCode": "009",
            "deviceFeatureCode": "199",
        }
    )
    return device


@pytest.fixture
def mock_api_client(mock_device: MagicMock) -> Generator[MagicMock]:
    """Mock HisenseApiClient."""
    with patch(
        "homeassistant.components.hisense_connectlife.HisenseApiClient",
        autospec=True,
    ) as mock_cls:
        client = mock_cls.return_value

        async def _get_devices() -> dict[str, MagicMock]:
            await mock_cls.call_args.kwargs["token"]()
            return client.async_get_devices.return_value

        client.async_get_devices = AsyncMock(side_effect=_get_devices)
        client.async_get_devices.return_value = {mock_device.device_id: mock_device}
        client.async_setup_websocket = AsyncMock()
        client.async_cleanup = AsyncMock()
        client.async_control_device = AsyncMock(return_value={"success": True})
        client.apply_websocket_message = MagicMock(return_value=mock_device)
        client.devices = {mock_device.device_id: mock_device}
        client.parsers = {}
        client.static_data = {}
        yield client
