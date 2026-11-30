"""Tests for the Hinen integration init module."""

import json
import time
from unittest.mock import AsyncMock, Mock, patch

from hinen_open_api.exceptions import HinenBackendError, UnauthorizedError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from yarl import URL

from homeassistant.components.application_credentials import (
    AuthorizationServer,
    ClientCredential,
)
from homeassistant.components.hinen_power.auth_config import (
    AsyncConfigEntryAuth,
    HinenImplementation,
)
from homeassistant.components.hinen_power.const import DOMAIN
from homeassistant.components.hinen_power.coordinator import HinenDataUpdateCoordinator
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.update_coordinator import UpdateFailed

from . import MockHinen
from .conftest import TOKEN_URL, ComponentSetup


def _device_infos(*device_ids: str):
    """Return an async generator of device infos."""

    async def _generate():
        for device_id in device_ids:
            device_info = Mock()
            device_info.id = device_id
            yield device_info

    return _generate()


def _device_detail(device_id: str):
    """Return an async generator with one device detail."""

    async def _generate():
        device_detail = Mock()
        device_detail.id = device_id
        device_detail.serial_number = f"SN_{device_id}"
        device_detail.device_name = f"Device {device_id}"
        device_detail.status = 1
        device_detail.alert_status = 0
        device_detail.properties = []
        yield device_detail

    return _generate()


async def test_async_setup_entry_success(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test successful setup of the integration."""
    config_entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.hinen_power.HinenDataUpdateCoordinator.async_config_entry_first_refresh",
            return_value=None,
        ),
        patch(
            "homeassistant.components.hinen_power.AsyncConfigEntryAuth.check_and_refresh_token",
            return_value=None,
        ),
    ):
        result = await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert result
    assert config_entry.state is ConfigEntryState.LOADED

    assert hasattr(config_entry, "runtime_data")
    assert config_entry.runtime_data is not None


@pytest.mark.parametrize("expires_at", [time.time() - 3600], ids=["expired"])
async def test_expired_token_refresh_success(
    hass: HomeAssistant,
    setup_integration: ComponentSetup,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test expired token is refreshed."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        TOKEN_URL,
        json={
            "data": {
                "accessToken": "updated-access-token",
                "refreshToken": "updated-refresh-token",
                "expiresIn": 3600,
            }
        },
    )

    service = MockHinen(hass)
    with patch(
        "homeassistant.components.hinen_power.AsyncConfigEntryAuth.get_resource",
        return_value=service,
    ):
        await setup_integration()

        entries = hass.config_entries.async_entries(DOMAIN)
        assert len(entries) == 1
        assert entries[0].state is ConfigEntryState.LOADED
        assert entries[0].data["token"]["access_token"] == "updated-access-token"
        assert entries[0].data["token"]["expires_in"] == 3600


async def test_get_resource_reuses_hinen_client(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Test the Hinen client is created once and reused."""
    config_entry.add_to_hass(hass)
    implementation = (
        await config_entry_oauth2_flow.async_get_config_entry_implementation(
            hass, config_entry
        )
    )
    auth = AsyncConfigEntryAuth(
        hass,
        config_entry_oauth2_flow.OAuth2Session(hass, config_entry, implementation),
    )

    with patch(
        "homeassistant.components.hinen_power.auth_config.HinenOpen"
    ) as mock_hinen_open:
        client = mock_hinen_open.return_value
        client.set_user_authentication = AsyncMock()

        first = await auth.get_resource()
        second = await auth.get_resource()

    assert first is second is client
    mock_hinen_open.assert_called_once()
    assert client.set_user_authentication.await_count == 2


async def test_async_unload_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test successful unload of the integration."""
    config_entry.add_to_hass(hass)

    with (
        patch(
            "homeassistant.components.hinen_power.HinenDataUpdateCoordinator.async_config_entry_first_refresh",
            return_value=None,
        ),
        patch(
            "homeassistant.components.hinen_power.AsyncConfigEntryAuth.check_and_refresh_token",
            return_value=None,
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("status", "expected_error_class"),
    [
        (400, OAuth2TokenRequestReauthError),
        (401, OAuth2TokenRequestReauthError),
        (403, OAuth2TokenRequestReauthError),
        (429, OAuth2TokenRequestTransientError),
        (500, OAuth2TokenRequestTransientError),
        (503, OAuth2TokenRequestTransientError),
    ],
)
async def test_token_request_error_mapping(
    hass: HomeAssistant,
    status: int,
    expected_error_class: type[Exception],
) -> None:
    """Test _token_request maps HTTP errors to correct OAuth2 exceptions."""
    impl = HinenImplementation(
        hass,
        domain="hinen_power",
        client_credential=ClientCredential("id", "secret"),
        authorization_server=AuthorizationServer(
            authorize_url="https://auth.url",
            token_url=TOKEN_URL,
        ),
    )

    mock_response = AsyncMock()
    mock_response.status = status
    mock_response.json.return_value = {}
    mock_response.request_info = Mock(url=URL(TOKEN_URL))
    mock_response.headers = {}
    mock_response.history = ()

    with patch(
        "homeassistant.components.hinen_power.auth_config.async_get_clientsession"
    ) as mock_session:
        mock_session.return_value.get.return_value.__aenter__ = AsyncMock(
            return_value=mock_response
        )

        with pytest.raises(expected_error_class):
            await impl._token_request({"some": "data"})


@pytest.mark.usefixtures("aioclient_mock")
async def test_token_request_error_invalid_json(hass: HomeAssistant) -> None:
    """Test _token_request raises OAuth2TokenRequestReauthError when response is not valid JSON."""
    impl = HinenImplementation(
        hass,
        domain="hinen_power",
        client_credential=ClientCredential("id", "secret"),
        authorization_server=AuthorizationServer(
            authorize_url="https://auth.url",
            token_url=TOKEN_URL,
        ),
    )

    mock_response = AsyncMock()
    mock_response.status = 400
    mock_response.json.side_effect = json.JSONDecodeError("bad", "", 0)
    mock_response.request_info = Mock(url=URL(TOKEN_URL))
    mock_response.headers = {}
    mock_response.history = ()

    with patch(
        "homeassistant.components.hinen_power.auth_config.async_get_clientsession"
    ) as mock_session:
        mock_session.return_value.get.return_value.__aenter__ = AsyncMock(
            return_value=mock_response
        )

        with pytest.raises(OAuth2TokenRequestReauthError):
            await impl._token_request({"some": "data"})


@pytest.mark.parametrize(
    ("exc", "expected_state"),
    [
        (
            OAuth2TokenRequestReauthError(
                request_info=Mock(),
                history=(),
                status=401,
                message="Unauthorized",
                domain=DOMAIN,
            ),
            ConfigEntryState.SETUP_ERROR,
        ),
        (
            OAuth2TokenRequestTransientError(
                request_info=Mock(),
                history=(),
                status=500,
                message="Server Error",
                domain=DOMAIN,
            ),
            ConfigEntryState.SETUP_RETRY,
        ),
    ],
)
async def test_async_setup_entry_check_and_refresh_token_errors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    exc: Exception,
    expected_state: ConfigEntryState,
) -> None:
    """Test async_setup_entry handles token refresh errors correctly."""
    config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.hinen_power.AsyncConfigEntryAuth.check_and_refresh_token",
        side_effect=exc,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is expected_state


async def test_coordinator_unauthorized_raises_config_entry_auth_failed(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test coordinator raises ConfigEntryAuthFailed on unauthorized access."""
    config_entry.add_to_hass(hass)
    await hass.async_block_till_done()

    mock_resource = AsyncMock()

    class UnauthorizedIterator:
        async def __anext__(self):
            raise UnauthorizedError("unauthorized")

        def __aiter__(self):
            return self

    mock_iter = UnauthorizedIterator()
    mock_resource.get_device_infos = Mock(return_value=_device_infos("device_1"))
    mock_resource.get_device_details = Mock(return_value=mock_iter)
    mock_auth = AsyncMock()
    mock_auth.get_resource = AsyncMock(return_value=mock_resource)

    coordinator = HinenDataUpdateCoordinator(hass, config_entry, mock_auth)

    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


async def test_coordinator_backend_error_raises_update_failed(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test coordinator raises UpdateFailed on backend errors."""
    config_entry.add_to_hass(hass)
    await hass.async_block_till_done()

    mock_resource = AsyncMock()

    class BackendErrorIterator:
        async def __anext__(self):
            raise HinenBackendError("backend error")

        def __aiter__(self):
            return self

    mock_iter = BackendErrorIterator()
    mock_resource.get_device_infos = Mock(return_value=_device_infos("device_1"))
    mock_resource.get_device_details = Mock(return_value=mock_iter)
    mock_auth = AsyncMock()
    mock_auth.get_resource = AsyncMock(return_value=mock_resource)

    coordinator = HinenDataUpdateCoordinator(hass, config_entry, mock_auth)

    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_coordinator_async_update_data(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test coordinator successfully updates data and returns correct structure."""
    config_entry.add_to_hass(hass)
    await hass.async_block_till_done()

    mock_resource = AsyncMock()
    mock_device_info = Mock()
    mock_device_info.id = "device_1"
    mock_device = Mock()
    mock_device.id = "device_1"
    mock_device.serial_number = "SN1"
    mock_device.device_name = "Test Device"
    mock_device.status = 1
    mock_device.alert_status = 0
    mock_device.properties = []

    class SuccessIterator:
        def __init__(self) -> None:
            self._done = False

        async def __anext__(self):
            if self._done:
                raise StopAsyncIteration
            self._done = True
            return mock_device

        def __aiter__(self):
            return self

    class DeviceInfoIterator:
        def __init__(self) -> None:
            self._done = False

        async def __anext__(self):
            if self._done:
                raise StopAsyncIteration
            self._done = True
            return mock_device_info

        def __aiter__(self):
            return self

    mock_resource.get_device_infos = Mock(return_value=DeviceInfoIterator())
    mock_resource.get_device_details = Mock(return_value=SuccessIterator())
    mock_auth = AsyncMock()
    mock_auth.get_resource = AsyncMock(return_value=mock_resource)

    coordinator = HinenDataUpdateCoordinator(hass, config_entry, mock_auth)
    result = await coordinator._async_update_data()

    assert "device_1" in result
    assert result["device_1"]["device_name"] == "Test Device"


async def test_coordinator_fetches_details_for_each_device(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test coordinator fetches details for every device."""
    config_entry.add_to_hass(hass)
    await hass.async_block_till_done()

    mock_resource = AsyncMock()
    mock_resource.get_device_infos = Mock(
        return_value=_device_infos("device_1", "device_2")
    )
    mock_resource.get_device_details = Mock(
        side_effect=lambda device_ids: _device_detail(device_ids[0])
    )
    mock_auth = AsyncMock()
    mock_auth.get_resource = AsyncMock(return_value=mock_resource)

    coordinator = HinenDataUpdateCoordinator(hass, config_entry, mock_auth)
    result = await coordinator._async_update_data()

    assert set(result) == {"device_1", "device_2"}
    assert result["device_1"]["device_name"] == "Device device_1"
    mock_resource.get_device_details.assert_any_call(["device_1"])
    mock_resource.get_device_details.assert_any_call(["device_2"])
