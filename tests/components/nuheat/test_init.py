"""NuHeat setup, token handling and migration tests."""

import time
from unittest.mock import AsyncMock, MagicMock, patch

from chemelex_nuheat import (
    NuHeatApiError,
    NuHeatAuthError,
    NuHeatDataError,
    NuHeatPermissionError,
    NuHeatRateLimitError,
    Thermostat,
)
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components.nuheat.application_credentials import TOKEN_URL
from homeassistant.components.nuheat.const import CONF_SERIAL_NUMBER, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)
from homeassistant.setup import async_setup_component

from .helpers import advance

pytestmark = pytest.mark.usefixtures("mock_credentials")


@pytest.mark.parametrize(
    ("force_refresh", "expires_in"),
    [pytest.param(False, -60, id="expired"), pytest.param(True, 3600, id="forced")],
)
async def test_refresh_token_rotation_is_stored(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    mock_nuheat_client_class: MagicMock,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    force_refresh: bool,
    expires_in: int,
) -> None:
    """The SDK token callback refreshes and stores rotated credentials."""
    data = {
        **mock_config_entry.data,
        CONF_TOKEN: {
            **mock_config_entry.data[CONF_TOKEN],
            "expires_at": time.time() + expires_in,
        },
    }
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, data=data)
    aioclient_mock.post(
        TOKEN_URL,
        json={
            "access_token": "rotated-access",
            "refresh_token": "rotated-refresh",
            "expires_in": 3600,
        },
    )

    async def poll() -> list[Thermostat]:
        assert (
            await mock_nuheat_client_class.call_args.args[1](force_refresh)
            == "rotated-access"
        )
        return []

    mock_nuheat_client.list_thermostats.side_effect = poll
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.data[CONF_TOKEN]["access_token"] == "rotated-access"
    assert mock_config_entry.data[CONF_TOKEN]["refresh_token"] == "rotated-refresh"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        pytest.param(400, ConfigEntryState.SETUP_ERROR, id="invalid-grant"),
        pytest.param(503, ConfigEntryState.SETUP_RETRY, id="transient"),
    ],
)
async def test_rejected_and_transient_refresh_tokens(
    hass: HomeAssistant,
    mock_nuheat_client: AsyncMock,
    mock_nuheat_client_class: MagicMock,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    status: int,
    expected: ConfigEntryState,
) -> None:
    """Real OAuth refresh failures map to authentication and retry states."""
    mock_config_entry.add_to_hass(hass)
    aioclient_mock.post(TOKEN_URL, status=status, json={"error": "invalid_grant"})

    async def poll() -> list[Thermostat]:
        await mock_nuheat_client_class.call_args.args[1](True)
        return []

    mock_nuheat_client.list_thermostats.side_effect = poll
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is expected


@pytest.mark.parametrize(
    ("error", "expected", "translation_key"),
    [
        pytest.param(
            NuHeatAuthError("expired"),
            ConfigEntryState.SETUP_ERROR,
            "authorization_expired",
            id="auth",
        ),
        pytest.param(
            NuHeatApiError("down"),
            ConfigEntryState.SETUP_RETRY,
            "update_failed",
            id="api",
        ),
        pytest.param(
            NuHeatDataError("bad data"),
            ConfigEntryState.SETUP_RETRY,
            "update_failed",
            id="data",
        ),
        pytest.param(
            NuHeatPermissionError("denied"),
            ConfigEntryState.SETUP_RETRY,
            "update_failed",
            id="permission",
        ),
    ],
)
async def test_initial_poll_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
    error: Exception,
    expected: ConfigEntryState,
    translation_key: str,
) -> None:
    """Poll failures distinguish expired credentials from unavailable data."""
    mock_config_entry.add_to_hass(hass)
    mock_nuheat_client.list_thermostats.side_effect = error
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is expected
    assert mock_config_entry.error_reason_translation_key == translation_key


async def test_implementation_temporarily_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
) -> None:
    """An unavailable OAuth provider retries without contacting the SDK."""
    mock_config_entry.add_to_hass(hass)
    with patch(
        "homeassistant.components.nuheat.async_get_config_entry_implementation",
        side_effect=ImplementationUnavailableError(),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_nuheat_client.list_thermostats.assert_not_awaited()


async def test_initial_poll_honors_retry_after(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    mock_config_entry: MockConfigEntry,
    mock_nuheat_client: AsyncMock,
) -> None:
    """Core retries setup no sooner than the regular polling interval."""
    mock_config_entry.add_to_hass(hass)
    mock_nuheat_client.list_thermostats.side_effect = NuHeatRateLimitError(60)
    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    assert mock_config_entry.error_reason_translation_key == "rate_limited"
    assert mock_config_entry.error_reason_translation_placeholders == {"seconds": "60"}
    mock_nuheat_client.list_thermostats.side_effect = None
    await advance(hass, freezer, 299)
    mock_nuheat_client.list_thermostats.assert_awaited_once()
    await advance(hass, freezer, 2)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert mock_config_entry.state is ConfigEntryState.LOADED


async def test_migrate_v1_entry(hass: HomeAssistant) -> None:
    """Strip credentials on setup and request reauthentication."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        unique_id="ABC123",
        data={
            CONF_SERIAL_NUMBER: "ABC123",
            CONF_USERNAME: "owner@example.com",
            CONF_PASSWORD: "obsolete-password",
        },
    )
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.version == 2
    assert entry.data == {CONF_SERIAL_NUMBER: "ABC123"}
    assert entry.unique_id == "ABC123"
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert len(flows) == 1
    assert flows[0]["step_id"] == "migration_confirm"


async def test_legacy_device_removal_before_reconnect(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """A legacy entry awaiting reauth has no coordinator for device removal."""
    assert await async_setup_component(hass, "config", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        unique_id="ABC123",
        data={CONF_SERIAL_NUMBER: "ABC123"},
    )
    entry.add_to_hass(hass)
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "ABC123")},
    )
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    response = await client.remove_device(device.id)
    assert not response["success"]
    assert device_registry.async_get(device.id) is not None
