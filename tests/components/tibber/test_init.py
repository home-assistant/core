"""Test loading of the Tibber config entry."""

import asyncio
from collections.abc import Awaitable, Callable
import time
from unittest.mock import ANY, MagicMock, patch

import aiohttp
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
import tibber

from homeassistant.components.recorder import Recorder
from homeassistant.components.tibber import DOMAIN
from homeassistant.components.tibber.application_credentials import TOKEN_URL
from homeassistant.components.tibber.const import (
    AUTH_IMPLEMENTATION,
    DATA_API_DEFAULT_SCOPES,
    DATA_API_METERS_SCOPE,
    DATA_API_PRICES_SCOPE,
)
from homeassistant.components.tibber.services import TibberService
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_ACCESS_TOKEN, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import create_tibber_home


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
@pytest.mark.parametrize(
    "update_info_side_effect",
    [
        pytest.param(None, id="empty_info"),
        pytest.param(TimeoutError(), id="timeout"),
        pytest.param(aiohttp.ClientError(), id="client_error"),
        pytest.param(tibber.RetryableHttpExceptionError(503), id="retryable_http"),
        pytest.param(tibber.FatalHttpExceptionError(500), id="fatal_http"),
    ],
)
async def test_setup_retries_without_home_info(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    tibber_mock: MagicMock,
    update_info_side_effect: Exception | None,
) -> None:
    """Setup is retried before fetching prices or setting up the platforms."""
    home = create_tibber_home()
    home.update_info.side_effect = update_info_side_effect
    tibber_mock.get_homes.return_value = [home]

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    home.update_info_and_price_info.assert_not_awaited()
    assert not er.async_entries_for_config_entry(entity_registry, config_entry.entry_id)


async def test_entry_unload(
    recorder_mock: Recorder, hass: HomeAssistant, mock_tibber_setup: MagicMock
) -> None:
    """Test unloading the entry."""
    entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, "tibber")
    assert entry.state is ConfigEntryState.LOADED

    mock_tibber_setup.set_access_token.reset_mock()
    await hass.config_entries.async_unload(entry.entry_id)
    mock_tibber_setup.rt_disconnect.assert_called_once()
    mock_tibber_setup.set_access_token.assert_not_called()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def _hang_forever() -> None:
    """Simulate a realtime disconnect that never completes."""
    await asyncio.Event().wait()


@pytest.mark.parametrize(
    "side_effect",
    [
        pytest.param(_hang_forever, id="timeout"),
        pytest.param(Exception("Disconnect failed"), id="exception"),
    ],
)
async def test_entry_unload_rt_disconnect_error(
    recorder_mock: Recorder,
    hass: HomeAssistant,
    mock_tibber_setup: MagicMock,
    side_effect: Exception | Callable[[], Awaitable[None]],
) -> None:
    """Test the entry unloads even if disconnecting the client fails."""
    entry = hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, "tibber")
    assert entry.state is ConfigEntryState.LOADED

    mock_tibber_setup.rt_disconnect.side_effect = side_effect
    with patch("homeassistant.components.tibber.DISCONNECT_TIMEOUT", 0.05):
        await hass.config_entries.async_unload(entry.entry_id)
    mock_tibber_setup.rt_disconnect.assert_called_once()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def _async_trigger_client_fetch(hass: HomeAssistant) -> None:
    """Make the integration fetch its client through a public action."""
    await hass.services.async_call(
        DOMAIN, TibberService.GET_PRICES, blocking=True, return_response=True
    )


@pytest.mark.usefixtures("recorder_mock", "mock_tibber_setup")
async def test_client_created_once_and_reused(
    hass: HomeAssistant,
    tibber_client_cls: MagicMock,
) -> None:
    """Ensure setup builds one authenticated client that later fetches reuse."""
    tibber_client_cls.assert_called_once_with(
        access_token="test-token",
        websession=ANY,
        time_zone=ANY,
        ssl=ANY,
        refresh_access_token=ANY,
    )

    # The library refreshes its own realtime token through this callback.
    refresh_access_token = tibber_client_cls.call_args.kwargs["refresh_access_token"]
    assert await refresh_access_token() == "test-token"

    await _async_trigger_client_fetch(hass)

    tibber_client_cls.assert_called_once()


@pytest.mark.usefixtures("recorder_mock", "mock_tibber_setup")
async def test_rotated_token_returned_by_refresh_callback(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    tibber_client_cls: MagicMock,
) -> None:
    """Ensure the refresh callback returns a rotated OAuth token."""
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "token": {**config_entry.data["token"], CONF_ACCESS_TOKEN: "token-2"},
        },
    )

    await _async_trigger_client_fetch(hass)

    tibber_client_cls.assert_called_once()
    refresh_access_token = tibber_client_cls.call_args.kwargs["refresh_access_token"]
    assert await refresh_access_token() == "token-2"


@pytest.mark.usefixtures("recorder_mock", "tibber_mock", "setup_credentials")
async def test_setup_missing_access_token_triggers_reauth(
    hass: HomeAssistant,
) -> None:
    """Ensure an OAuth token without an access token triggers reauthentication."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            AUTH_IMPLEMENTATION: DOMAIN,
            "token": {
                "refresh_token": "refresh-token",
                "token_type": "Bearer",
                "expires_at": time.time() + 3600,
            },
        },
        unique_id="tibber",
    )
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
@pytest.mark.parametrize(
    ("update_info_side_effect", "expected_state"),
    [
        pytest.param(None, ConfigEntryState.LOADED, id="loaded"),
        pytest.param(TimeoutError(), ConfigEntryState.SETUP_RETRY, id="setup_retry"),
    ],
)
async def test_setup_removes_notify_entity(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    entity_registry: er.EntityRegistry,
    tibber_mock: MagicMock,
    update_info_side_effect: Exception | None,
    expected_state: ConfigEntryState,
) -> None:
    """Ensure setup removes the old notify entity, even if Tibber is unreachable."""
    tibber_mock.update_info.side_effect = update_info_side_effect
    notify_entity = entity_registry.async_get_or_create(
        Platform.NOTIFY, DOMAIN, config_entry.entry_id, config_entry=config_entry
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is expected_state
    assert entity_registry.async_get(notify_entity.entity_id) is None


@pytest.mark.usefixtures("recorder_mock", "setup_credentials")
@pytest.mark.parametrize(
    ("missing_scope", "real_time_consumption", "expected_state", "expected_sources"),
    [
        pytest.param(None, True, ConfigEntryState.LOADED, [], id="all_scopes"),
        pytest.param(
            DATA_API_PRICES_SCOPE,
            False,
            ConfigEntryState.SETUP_ERROR,
            [SOURCE_REAUTH],
            id="without_prices",
        ),
        pytest.param(
            DATA_API_METERS_SCOPE,
            True,
            ConfigEntryState.LOADED,
            [SOURCE_REAUTH],
            id="without_meters",
        ),
        pytest.param(
            DATA_API_METERS_SCOPE,
            False,
            ConfigEntryState.LOADED,
            [],
            id="without_meters_no_live_data",
        ),
    ],
)
async def test_missing_scope_starts_reauth(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    realtime_home: MagicMock,
    missing_scope: str | None,
    real_time_consumption: bool,
    expected_state: ConfigEntryState,
    expected_sources: list[str],
) -> None:
    """A token without a needed scope starts reauthentication."""
    realtime_home.has_real_time_consumption = real_time_consumption
    scopes = [scope for scope in DATA_API_DEFAULT_SCOPES if scope != missing_scope]
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "token": {**config_entry.data["token"], "scope": " ".join(scopes)},
        },
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is expected_state
    assert [
        flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()
    ] == expected_sources


@pytest.mark.usefixtures("recorder_mock", "setup_credentials", "realtime_home")
async def test_missing_scope_after_token_refresh_starts_reauth(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """The scopes are those of the refreshed token, not of the expired one."""
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "token": {**config_entry.data["token"], "expires_at": time.time() - 60},
        },
    )
    aioclient_mock.post(
        TOKEN_URL,
        json={
            "access_token": "new-token",
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": DATA_API_PRICES_SCOPE,
        },
    )

    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
