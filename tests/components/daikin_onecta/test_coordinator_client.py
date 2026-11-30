"""Tests for the Daikin Onecta coordinator client adapter."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import RequestInfo
from daikin_onecta import (
    OnectaApiError,
    OnectaAuthenticationError,
    OnectaClient,
    OnectaConnectionError,
    OnectaRateLimitError,
)
from daikin_onecta.rate_limit import RateLimit
from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry
from yarl import URL

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.components.daikin_onecta.coordinator import (
    OnectaDataUpdateCoordinator,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import OAuth2TokenRequestReauthError
from homeassistant.helpers.entity_component import async_update_entity
from homeassistant.helpers.update_coordinator import (
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .conftest import MockOnectaClient
from .test_climate_snapshots import _async_setup_fixture, _load_gateway_devices


async def test_get_device_details_propagates_connection_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_onecta_client: MockOnectaClient,
) -> None:
    """Translate connection errors and retry config-entry setup."""
    mock_onecta_client.get_gateway_devices.side_effect = OnectaConnectionError(
        "network unavailable",
        method="GET",
        path="/v1/gateway-devices",
    )
    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow."
        "async_get_config_entry_implementation",
        return_value=MagicMock(),
    ):
        assert not await hass.config_entries.async_setup(config_entry.entry_id)

    coordinator = config_entry.runtime_data
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not coordinator.last_update_success
    assert isinstance(coordinator.last_exception, UpdateFailedUnreachable)
    assert coordinator.last_exception.translation_key == "connection_failed"
    mock_onecta_client.get_gateway_devices.assert_awaited_once_with()


async def test_access_token(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Return the OAuth access token after ensuring it is valid."""
    api = OnectaDataUpdateCoordinator(hass, config_entry, MagicMock())
    api.session.async_ensure_token_valid = AsyncMock()
    with patch.object(
        type(api.session),
        "token",
        new_callable=lambda: property(lambda self: {"access_token": "token"}),
    ):
        assert await api.async_get_access_token() == "token"
    api.session.async_ensure_token_valid.assert_awaited_once()


async def test_get_device_details_rate_limit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_onecta_client: MockOnectaClient,
) -> None:
    """Translate rate limits and retry config-entry setup after the deadline."""
    mock_onecta_client.get_gateway_devices.side_effect = OnectaRateLimitError(
        RateLimit(retry_after=60),
        method="GET",
        path="/v1/gateway-devices",
    )
    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow."
        "async_get_config_entry_implementation",
        return_value=MagicMock(),
    ):
        assert not await hass.config_entries.async_setup(config_entry.entry_id)

    coordinator = config_entry.runtime_data
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not coordinator.last_update_success
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.last_exception.translation_key == "rate_limit_exceeded"
    assert coordinator.last_exception.retry_after == 60
    mock_onecta_client.get_gateway_devices.assert_awaited_once_with()


async def test_get_device_details_respects_cooldown(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_onecta_client: MockOnectaClient,
) -> None:
    """Keep cached data when refreshing during a successful write cooldown."""
    await _async_setup_fixture(hass, config_entry, "minimal_data")
    coordinator = config_entry.runtime_data
    mock_onecta_client.get_gateway_devices.reset_mock()
    command = AsyncMock()
    entity_id = hass.states.async_entity_ids(CLIMATE_DOMAIN)[0]

    assert await coordinator.async_execute_command(command)
    await async_update_entity(hass, entity_id)

    assert coordinator.last_update_success
    mock_onecta_client.get_gateway_devices.assert_not_awaited()


async def test_get_device_details_uses_utc_across_dst_rollback(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_onecta_client: MockOnectaClient,
    freezer: FrozenDateTimeFactory,
) -> None:
    """End cooldown based on elapsed time, not the local DST clock."""
    freezer.move_to(datetime(2026, 10, 25, 0, 59, tzinfo=UTC))
    await _async_setup_fixture(hass, config_entry, "minimal_data")
    coordinator = config_entry.runtime_data
    mock_onecta_client.get_gateway_devices.reset_mock()
    mock_onecta_client.get_gateway_devices.return_value = _load_gateway_devices(
        "minimal_data"
    )
    entity_id = hass.states.async_entity_ids(CLIMATE_DOMAIN)[0]
    assert await coordinator.async_execute_command(AsyncMock())

    freezer.move_to(datetime(2026, 10, 25, 1, 1, tzinfo=UTC))
    await async_update_entity(hass, entity_id)

    assert coordinator.last_update_success
    mock_onecta_client.get_gateway_devices.assert_awaited_once_with()


async def test_write_success(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Record successful writes."""
    api = OnectaDataUpdateCoordinator(hass, config_entry, MagicMock())
    command = AsyncMock()

    assert await api.async_execute_command(command)
    command.assert_awaited_once_with(api.client)
    assert api.last_patch_call is not None


@pytest.mark.parametrize("status", [401, 403])
async def test_write_authentication_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    status: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Use translated action errors without starting an unsupported reauth flow."""
    api = OnectaDataUpdateCoordinator(hass, config_entry, MagicMock())
    command = AsyncMock(
        side_effect=OnectaAuthenticationError(
            status=status, method="PATCH", path="/v1/management-points/point"
        )
    )

    with (
        caplog.at_level("DEBUG"),
        patch.object(config_entry, "async_start_reauth") as start_reauth,
    ):
        assert not await api.async_execute_command(command)

    start_reauth.assert_not_called()
    assert api.last_patch_call is None
    assert (
        f"Daikin request PATCH /v1/management-points/point failed authentication "
        f"with HTTP {status}" in caplog.text
    )


async def test_write_preserves_oauth_token_rejection(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
) -> None:
    """Propagate token-provider OAuth failures from the pinned client unchanged."""
    api = OnectaDataUpdateCoordinator(hass, config_entry, MagicMock())
    url = URL("https://idp.onecta.daikineurope.com/v1/oidc/token")
    token_error = OAuth2TokenRequestReauthError(
        domain=config_entry.domain,
        request_info=RequestInfo(url=url, method="POST", headers={}, real_url=url),
        status=401,
        message="invalid_grant",
    )

    async def token_provider() -> str:
        raise token_error

    api._client = OnectaClient(MagicMock(), token_provider)

    async def command(client: OnectaClient) -> None:
        await client.patch_characteristic("gateway", "zone", "temperatureControl", 21)

    with pytest.raises(OAuth2TokenRequestReauthError) as err:
        await api.async_execute_command(command)

    assert err.value is token_error
    assert api.last_patch_call is None


async def test_write_api_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Return false for API write failures."""
    api = OnectaDataUpdateCoordinator(hass, config_entry, MagicMock())
    command = AsyncMock(
        side_effect=OnectaApiError(
            500, "failed", method="PATCH", path="/v1/management-points/point"
        )
    )

    assert not await api.async_execute_command(command)
    assert api.last_patch_call is None
    assert (
        "Daikin request PATCH /v1/management-points/point failed with HTTP 500"
        in caplog.text
    )


async def test_write_connection_error(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Return false for connection failures without recording a successful write."""
    api = OnectaDataUpdateCoordinator(hass, config_entry, MagicMock())
    command = AsyncMock(
        side_effect=OnectaConnectionError(
            "network unavailable",
            method="PATCH",
            path="/v1/management-points/point",
        )
    )

    assert not await api.async_execute_command(command)
    assert api.last_patch_call is None
    assert (
        "Daikin request PATCH /v1/management-points/point failed to connect: "
        "network unavailable" in caplog.text
    )


async def test_write_rate_limit(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Return false for rate-limited writes."""
    api = OnectaDataUpdateCoordinator(hass, config_entry, MagicMock())
    command = AsyncMock(
        side_effect=OnectaRateLimitError(
            RateLimit(retry_after=60),
            method="PATCH",
            path="/v1/management-points/point",
        )
    )

    assert not await api.async_execute_command(command)
    assert api.last_patch_call is None
    assert (
        "Daikin request PATCH /v1/management-points/point was rate limited; "
        "retry after 60 seconds" in caplog.text
    )


async def test_write_timeout(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Return false when refreshing the OAuth token times out during a write."""
    api = OnectaDataUpdateCoordinator(hass, config_entry, MagicMock())
    command = AsyncMock(side_effect=TimeoutError)

    assert not await api.async_execute_command(command)
    assert api.last_patch_call is None
    assert "Daikin request timed out" in caplog.text


async def test_unknown_rate_limit_uses_default_polling_budget(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Use the conservative polling budget when response headers are absent."""
    coordinator = OnectaDataUpdateCoordinator(hass, config_entry, MagicMock())
    coordinator.client.rate_limit = RateLimit()
    assert coordinator._polling_intervals() == (
        timedelta(seconds=594),
        timedelta(seconds=1782),
    )
