"""Test the Hisense ConnectLife integration setup."""

from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientError
from connectlife_cloud import OAUTH2_TOKEN
from connectlife_cloud.exceptions import ConnectLifeCloudAuthError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
)


async def test_setup_entry(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
) -> None:
    """Test a successful setup and unload."""
    mock_config_entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.LOADED
    mock_api_client.async_get_devices.assert_awaited()
    mock_api_client.async_setup_websocket.assert_awaited()

    assert await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.NOT_LOADED
    mock_api_client.async_cleanup.assert_awaited()


async def test_setup_entry_auth_failed(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_api_client: MagicMock,
) -> None:
    """Test setup when the cloud API rejects the token."""
    mock_api_client.async_get_devices.side_effect = ConnectLifeCloudAuthError(
        "invalid token"
    )
    mock_config_entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    mock_api_client.async_cleanup.assert_awaited()


async def test_setup_entry_implementation_unavailable(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup when the OAuth implementation is missing."""
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.components.hisense_connectlife.async_get_config_entry_implementation",
        new=AsyncMock(side_effect=ImplementationUnavailableError),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


def _expire_token(mock_config_entry: MockConfigEntry) -> None:
    """Force the next setup to refresh the access token."""
    mock_config_entry.data["token"]["expires_at"] = 0


@pytest.mark.parametrize(
    ("response", "expected_state"),
    [
        ({"status": 429}, ConfigEntryState.SETUP_RETRY),
        ({"status": 500}, ConfigEntryState.SETUP_RETRY),
        ({"status": 401}, ConfigEntryState.SETUP_ERROR),
        (
            {"json": {"refresh_token": "new-refresh", "expires_in": 60}},
            ConfigEntryState.SETUP_RETRY,
        ),
    ],
)
async def test_setup_entry_token_refresh_failure(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    response: dict[str, object],
    expected_state: ConfigEntryState,
) -> None:
    """Test token refresh treats rate limits as retryable and auth errors as fatal."""
    _expire_token(mock_config_entry)
    mock_config_entry.add_to_hass(hass)
    aioclient_mock.post(OAUTH2_TOKEN, **response)

    assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is expected_state
    assert "redirect_uri" not in aioclient_mock.mock_calls[0][2]


async def test_setup_entry_token_refresh_client_error(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup retries when the token endpoint cannot be reached."""
    _expire_token(mock_config_entry)
    mock_config_entry.add_to_hass(hass)

    with patch(
        "homeassistant.helpers.config_entry_oauth2_flow.OAuth2Session.async_ensure_token_valid",
        new=AsyncMock(side_effect=ClientError),
    ):
        assert not await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
