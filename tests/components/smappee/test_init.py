"""Tests for the Smappee component init module."""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http import HTTPStatus
import re
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
import requests_mock

from homeassistant.components.smappee.const import DOMAIN, TOKEN_URL
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_USER,
    SOURCE_ZEROCONF,
    ConfigEntryState,
)
from homeassistant.const import CONF_CLIENT_ID, CONF_CLIENT_SECRET
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import OAuth2TokenRequestReauthError
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)
from homeassistant.setup import async_setup_component

MOCK_TOKEN_RESPONSE = {
    "refresh_token": "mock-refresh-token",
    "access_token": "mock-access-token",
    "type": "Bearer",
    "expires_in": 60,
}


@contextmanager
def _hang_executor_job(hass: HomeAssistant, name: str) -> Iterator[None]:
    """Make the executor job with the given function name never finish."""
    original = hass.async_add_executor_job

    def _add_executor_job(target: Callable[..., Any], *args: Any) -> Any:
        if getattr(target, "__name__", None) == name:
            return hass.loop.create_future()
        return original(target, *args)

    with patch.object(hass, "async_add_executor_job", _add_executor_job):
        yield


@pytest.fixture
async def cloud_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Set up the Smappee component and return a cloud entry with expired token."""
    assert await async_setup_component(
        hass,
        DOMAIN,
        {DOMAIN: {CONF_CLIENT_ID: "1234", CONF_CLIENT_SECRET: "5678"}},
    )
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="smappeeCloud",
        source=SOURCE_USER,
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": "mock-access-token",
                "refresh_token": "mock-refresh-token",
                "expires_at": 0,
                "token_type": "Bearer",
            },
        },
    )
    config_entry.add_to_hass(hass)
    return config_entry


async def test_unload_config_entry(hass: HomeAssistant) -> None:
    """Test unload config entry flow."""
    with (
        patch("pysmappee.api.SmappeeLocalApi.logon", return_value={}),
        patch(
            "pysmappee.api.SmappeeLocalApi.load_advanced_config",
            return_value=[{"key": "mdnsHostName", "value": "Smappee1006000212"}],
        ),
        patch(
            "pysmappee.api.SmappeeLocalApi.load_command_control_config", return_value=[]
        ),
        patch(
            "pysmappee.api.SmappeeLocalApi.load_instantaneous",
            return_value=[{"key": "phase0ActivePower", "value": 0}],
        ),
    ):
        config_entry = MockConfigEntry(
            domain=DOMAIN,
            data={"host": "1.2.3.4"},
            unique_id="smappee1006000212",
            source=SOURCE_ZEROCONF,
        )
        config_entry.add_to_hass(hass)
        assert len(hass.config_entries.async_entries(DOMAIN)) == 1

        entry = hass.config_entries.async_entries(DOMAIN)[0]
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert not hass.data.get(DOMAIN)


async def test_oauth_implementation_not_available(hass: HomeAssistant) -> None:
    """Test that unavailable OAuth implementation raises ConfigEntryNotReady."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="smappeeCloud",
        source=SOURCE_USER,
        data={
            "auth_implementation": DOMAIN,
            "token": {
                "access_token": "mock-access-token",
                "refresh_token": "mock-refresh-token",
                "expires_at": 9999999999,
                "token_type": "Bearer",
            },
        },
    )
    config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow.async_get_config_entry_implementation",
        side_effect=ImplementationUnavailableError,
    ):
        await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_token_refresh_auth_failure_on_setup(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a token refresh auth failure during setup starts a reauth flow."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], status=HTTPStatus.UNAUTHORIZED)

    with patch("pysmappee.Smappee.load_service_locations") as mock_load:
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()

    assert cloud_entry.state is ConfigEntryState.SETUP_ERROR
    mock_load.assert_not_called()
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == cloud_entry.entry_id


async def test_token_refresh_server_error_on_setup(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a token refresh server error during setup retries setup."""
    aioclient_mock.post(
        TOKEN_URL["PRODUCTION"], status=HTTPStatus.INTERNAL_SERVER_ERROR
    )

    with patch("pysmappee.Smappee.load_service_locations") as mock_load:
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()

    assert cloud_entry.state is ConfigEntryState.SETUP_RETRY
    mock_load.assert_not_called()
    assert not hass.config_entries.flow.async_progress()


async def test_token_refresh_auth_failure_after_setup(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    requests_mock: requests_mock.Mocker,
) -> None:
    """Test a token refresh auth failure after an API 401 starts a reauth flow."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], json=MOCK_TOKEN_RESPONSE)
    with patch("pysmappee.Smappee.load_service_locations"):
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()
    assert cloud_entry.state is ConfigEntryState.LOADED

    hass.config_entries.async_update_entry(
        cloud_entry,
        data={
            **cloud_entry.data,
            "token": {**cloud_entry.data["token"], "expires_at": 0},
        },
    )
    aioclient_mock.clear_requests()
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], status=HTTPStatus.UNAUTHORIZED)
    requests_mock.get(re.compile("servicelocation"), status_code=401)

    smappee_api = cloud_entry.runtime_data.smappee.smappee_api
    with pytest.raises(OAuth2TokenRequestReauthError):
        await hass.async_add_executor_job(smappee_api.get_service_locations)
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["context"]["entry_id"] == cloud_entry.entry_id


async def test_update_timeout_does_not_block_updates(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a cloud update that never returns times out instead of hanging."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], json=MOCK_TOKEN_RESPONSE)
    with patch("pysmappee.Smappee.load_service_locations"):
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()
    assert cloud_entry.state is ConfigEntryState.LOADED

    smappee_base = cloud_entry.runtime_data
    with (
        patch("homeassistant.components.smappee.CLOUD_TIMEOUT", 0.01),
        _hang_executor_job(hass, "_update"),
    ):
        await smappee_base.async_update()
    assert "Timeout while updating Smappee data" in caplog.text

    with patch.object(
        smappee_base.smappee, "update_trends_and_appliance_states"
    ) as mock_update:
        await smappee_base.async_update(no_throttle=True)
    mock_update.assert_called_once()


async def test_setup_timeout_retries_setup(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a cloud request that never returns during setup retries setup."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], json=MOCK_TOKEN_RESPONSE)
    with (
        patch("homeassistant.components.smappee.CLOUD_TIMEOUT", 0.01),
        _hang_executor_job(hass, "load_service_locations"),
    ):
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()

    assert cloud_entry.state is ConfigEntryState.SETUP_RETRY


async def test_refresh_tokens_timeout(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a token refresh that never returns times out and is cancelled."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], json=MOCK_TOKEN_RESPONSE)
    with patch("pysmappee.Smappee.load_service_locations"):
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()
    assert cloud_entry.state is ConfigEntryState.LOADED

    smappee_api = cloud_entry.runtime_data.smappee.smappee_api
    cancelled = asyncio.Event()

    async def _hang() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    with (
        patch("homeassistant.components.smappee.api.TOKEN_REFRESH_TIMEOUT", 0.01),
        patch.object(smappee_api.session, "async_ensure_token_valid", _hang),
        pytest.raises(TimeoutError),
    ):
        await hass.async_add_executor_job(smappee_api.refresh_tokens)

    async with asyncio.timeout(1):
        await cancelled.wait()


async def test_update_renews_realtime_tracking(
    hass: HomeAssistant,
    cloud_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test an update renews stale realtime tracking on the cloud MQTT broker."""
    aioclient_mock.post(TOKEN_URL["PRODUCTION"], json=MOCK_TOKEN_RESPONSE)
    with patch("pysmappee.Smappee.load_service_locations"):
        await hass.config_entries.async_setup(cloud_entry.entry_id)
        await hass.async_block_till_done()
    assert cloud_entry.state is ConfigEntryState.LOADED

    smappee_base = cloud_entry.runtime_data
    stale = MagicMock(_last_tracking=0, _last_heartbeat=0)
    fresh = MagicMock(_last_tracking=time.time(), _last_heartbeat=time.time())
    smappee_base.smappee.service_locations.update(
        {
            1: MagicMock(mqtt_connection_central=stale),
            2: MagicMock(mqtt_connection_central=fresh),
            3: MagicMock(mqtt_connection_central=None),
        }
    )

    with patch.object(
        smappee_base.smappee, "update_trends_and_appliance_states"
    ) as mock_update:
        await smappee_base.async_update(no_throttle=True)

    mock_update.assert_called_once()
    stale._publish_tracking.assert_called_once()
    stale._publish_heartbeat.assert_called_once()
    fresh._publish_tracking.assert_not_called()
    fresh._publish_heartbeat.assert_not_called()
