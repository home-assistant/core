"""Test Volvo init."""

from collections.abc import Awaitable, Callable
from datetime import timedelta
from http import HTTPStatus
import time
from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from volvocarsapi.api import VolvoCarsApi
from volvocarsapi.auth import (
    LEGACY_VOLVOID_SERVER,
    VOLVOID_MIGRATION_URL,
    VOLVOID_SERVER,
)
from volvocarsapi.models import VolvoApiException, VolvoAuthException

from homeassistant.components.volvo.api import TOKEN_REFRESH_FORBIDDEN_GRACE
from homeassistant.components.volvo.const import DATA_REFRESH_FORBIDDEN, DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)

from . import configure_mock
from .const import LEGACY_CLIENT_ID, MOCK_ACCESS_TOKEN, SERVER_TOKEN_RESPONSE

VOLVOID_MIGRATION_ISSUE_ID = "volvoid_migration_{entry_id}"


@pytest.mark.usefixtures("mock_api")
async def test_setup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test setting up the integration."""
    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED

    assert await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.usefixtures("mock_api")
async def test_token_refresh_success(
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test where token refresh succeeds."""

    assert mock_config_entry.data[CONF_TOKEN]["access_token"] == MOCK_ACCESS_TOKEN

    assert await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.LOADED

    # Verify token
    assert len(aioclient_mock.mock_calls) == 1
    assert (
        mock_config_entry.data[CONF_TOKEN]["access_token"]
        == SERVER_TOKEN_RESPONSE["access_token"]
    )


@pytest.mark.parametrize(
    ("token_response", "expected_state"),
    [
        pytest.param(
            HTTPStatus.INTERNAL_SERVER_ERROR,
            ConfigEntryState.SETUP_RETRY,
            id="server_error",
        ),
        pytest.param(
            HTTPStatus.NOT_FOUND, ConfigEntryState.SETUP_ERROR, id="client_error"
        ),
    ],
)
async def test_token_refresh_fail(
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    setup_integration: Callable[[], Awaitable[bool]],
    token_response: HTTPStatus,
    expected_state: ConfigEntryState,
) -> None:
    """Test where token refresh fails."""

    aioclient_mock.post(VOLVOID_SERVER.token_url, status=token_response)

    assert not await setup_integration()
    assert mock_config_entry.state is expected_state


async def test_token_refresh_reauth(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test where token refresh indicates unauthorized."""

    aioclient_mock.post(VOLVOID_SERVER.token_url, status=HTTPStatus.BAD_REQUEST)

    assert not await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR

    flows = hass.config_entries.flow.async_progress()
    assert flows
    assert flows[0]["handler"] == DOMAIN
    assert flows[0]["step_id"] == "reauth_confirm"


async def test_token_refresh_forbidden_retries_setup(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test a forbidden token refresh retries setup with backoff until the grace ends."""
    # The token expired long ago, like after Home Assistant was stopped
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_TOKEN: {
                **mock_config_entry.data[CONF_TOKEN],
                "expires_at": time.time()
                - 2 * TOKEN_REFRESH_FORBIDDEN_GRACE.total_seconds(),
            },
        },
    )
    aioclient_mock.post(VOLVOID_SERVER.token_url, status=HTTPStatus.FORBIDDEN)

    assert not await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert aioclient_mock.call_count == 1

    # Setup retries follow the backoff instead of the default setup retry delays
    async def _advance(delta: timedelta) -> None:
        freezer.tick(delta)
        async_fire_time_changed(hass)
        await hass.async_block_till_done()

    for minutes in (2, 4, 8, 16):
        aioclient_mock.clear_requests()
        aioclient_mock.post(VOLVOID_SERVER.token_url, status=HTTPStatus.FORBIDDEN)
        for _ in range(minutes - 1):
            await _advance(timedelta(minutes=1))
        assert aioclient_mock.call_count == 0
        await _advance(timedelta(minutes=1, seconds=1))
        assert aioclient_mock.call_count == 1
        assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
        assert not hass.config_entries.flow.async_progress()

    await _advance(timedelta(minutes=32, seconds=1))

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_token_refresh_forbidden_skips_missed_retries(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test retries missed while the entry was not loaded are skipped."""
    aioclient_mock.post(VOLVOID_SERVER.token_url, status=HTTPStatus.FORBIDDEN)

    assert not await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    # Like an entry that was disabled and enabled again after the retries
    # at 2, 6 and 14 minutes
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    freezer.tick(timedelta(minutes=20))
    aioclient_mock.clear_requests()
    aioclient_mock.post(VOLVOID_SERVER.token_url, status=HTTPStatus.FORBIDDEN)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert aioclient_mock.call_count == 1
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    freezer.tick(timedelta(minutes=9))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert aioclient_mock.call_count == 1

    # Next retry is at 30 minutes
    freezer.tick(timedelta(minutes=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert aioclient_mock.call_count == 2
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_token_refresh_forbidden_after_grace_starts_reauth(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test a 403 after the grace period starts reauth without catching up."""
    aioclient_mock.post(VOLVOID_SERVER.token_url, status=HTTPStatus.FORBIDDEN)

    assert not await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    # Like an entry that was disabled and enabled again much later
    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    freezer.tick(TOKEN_REFRESH_FORBIDDEN_GRACE + timedelta(minutes=1))
    aioclient_mock.clear_requests()
    aioclient_mock.post(VOLVOID_SERVER.token_url, status=HTTPStatus.FORBIDDEN)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert aioclient_mock.call_count == 1
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


@pytest.mark.usefixtures("mock_api")
async def test_token_refresh_forbidden_new_token_skips_backoff(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test a new refresh token is tried right away, ignoring the backoff."""
    aioclient_mock.post(VOLVOID_SERVER.token_url, status=HTTPStatus.FORBIDDEN)

    assert not await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            CONF_TOKEN: {
                **mock_config_entry.data[CONF_TOKEN],
                "refresh_token": "new-refresh-token",
            },
        },
    )
    aioclient_mock.clear_requests()
    aioclient_mock.post(VOLVOID_SERVER.token_url, json=SERVER_TOKEN_RESPONSE)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert aioclient_mock.call_count == 1
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_remove_entry_clears_forbidden_refresh(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test removing the entry forgets its forbidden token refresh."""
    aioclient_mock.post(VOLVOID_SERVER.token_url, status=HTTPStatus.FORBIDDEN)

    assert not await setup_integration()
    assert mock_config_entry.entry_id in hass.data[DATA_REFRESH_FORBIDDEN]

    await hass.config_entries.async_remove(mock_config_entry.entry_id)

    assert mock_config_entry.entry_id not in hass.data[DATA_REFRESH_FORBIDDEN]


async def test_no_vehicle(
    mock_config_entry: MockConfigEntry,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test no vehicle during coordinator setup."""
    mock_method: AsyncMock = mock_api.async_get_vehicle_details

    configure_mock(mock_method, return_value=None, side_effect=None)
    assert not await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_vehicle_auth_failure(
    mock_config_entry: MockConfigEntry,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
) -> None:
    """Test auth failure during coordinator setup."""
    mock_method: AsyncMock = mock_api.async_get_vehicle_details

    configure_mock(mock_method, return_value=None, side_effect=VolvoAuthException())
    assert not await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR


@pytest.mark.parametrize(
    "api_method",
    [
        pytest.param("async_get_vehicle_details", id="vehicle_details"),
        pytest.param("async_get_commands", id="supported_commands"),
    ],
)
async def test_context_api_failure_retries_setup(
    mock_config_entry: MockConfigEntry,
    setup_integration: Callable[[], Awaitable[bool]],
    mock_api: VolvoCarsApi,
    api_method: str,
) -> None:
    """Test that a transient API failure while loading vehicle context retries setup."""
    configure_mock(getattr(mock_api, api_method), side_effect=VolvoApiException)

    assert not await setup_integration()
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_oauth_implementation_not_available(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that unavailable OAuth implementation raises ConfigEntryNotReady."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.volvo.async_get_config_entry_implementation",
        side_effect=ImplementationUnavailableError,
    ):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize("client_id", [LEGACY_CLIENT_ID])
@pytest.mark.parametrize(
    ("token_response", "expected_state"),
    [
        pytest.param(HTTPStatus.OK, ConfigEntryState.LOADED, id="setup_succeeds"),
        pytest.param(
            HTTPStatus.BAD_REQUEST, ConfigEntryState.SETUP_ERROR, id="refresh_fails"
        ),
    ],
)
@pytest.mark.usefixtures("mock_api")
async def test_volvoid_migration_issue_created(
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    setup_integration: Callable[[], Awaitable[bool]],
    token_response: HTTPStatus,
    expected_state: ConfigEntryState,
) -> None:
    """Test that a legacy credential raises the Volvo ID migration issue."""
    aioclient_mock.post(
        LEGACY_VOLVOID_SERVER.token_url,
        status=token_response,
        json=SERVER_TOKEN_RESPONSE,
    )

    await setup_integration()
    assert mock_config_entry.state is expected_state

    issue = issue_registry.async_get_issue(
        DOMAIN,
        VOLVOID_MIGRATION_ISSUE_ID.format(entry_id=mock_config_entry.entry_id),
    )
    assert issue is not None
    assert issue.is_fixable
    assert not issue.is_persistent
    assert issue.learn_more_url == VOLVOID_MIGRATION_URL
    assert issue.data == {"entry_id": mock_config_entry.entry_id}


@pytest.mark.usefixtures("mock_api")
async def test_volvoid_migration_issue_deleted(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test that a new credential removes the Volvo ID migration issue."""
    issue_id = VOLVOID_MIGRATION_ISSUE_ID.format(entry_id=mock_config_entry.entry_id)
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=True,
        severity=ir.IssueSeverity.WARNING,
        translation_key="volvoid_migration",
        translation_placeholders={"name": mock_config_entry.title},
    )

    assert await setup_integration()

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize("client_id", [LEGACY_CLIENT_ID])
@pytest.mark.usefixtures("mock_api")
async def test_volvoid_migration_issue_removed_with_entry(
    hass: HomeAssistant,
    issue_registry: ir.IssueRegistry,
    mock_config_entry: MockConfigEntry,
    setup_integration: Callable[[], Awaitable[bool]],
) -> None:
    """Test that removing the entry removes the Volvo ID migration issue."""
    issue_id = VOLVOID_MIGRATION_ISSUE_ID.format(entry_id=mock_config_entry.entry_id)
    assert await setup_integration()
    assert issue_registry.async_get_issue(DOMAIN, issue_id) is not None

    await hass.config_entries.async_remove(mock_config_entry.entry_id)

    assert issue_registry.async_get_issue(DOMAIN, issue_id) is None
