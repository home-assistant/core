"""Tests for the NuHeat integration."""

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.nuheat.const import CONF_SERIAL_NUMBER, DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)

from .helpers import ACCOUNT_SUBJECT, FakeOAuthImplementation, oauth_data


@pytest.mark.asyncio
async def test_refresh_token_rotation_is_stored(
    hass: HomeAssistant, mock_nuheat_client: AsyncMock
) -> None:
    """Test rotated refresh tokens are persisted in the config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "auth_implementation": "test",
            CONF_TOKEN: {
                "access_token": "expired-access",
                "refresh_token": "old-refresh",
                "expires_at": time.time() - 60,
                "expires_in": 0,
            },
        },
        unique_id=ACCOUNT_SUBJECT,
        version=2,
    )
    entry.add_to_hass(hass)

    async def poll() -> list:
        await client.call_args.args[1](False)
        return []

    mock_nuheat_client.list_thermostats.side_effect = poll
    with (
        patch(
            "homeassistant.components.nuheat.NuHeatClient",
            return_value=mock_nuheat_client,
        ) as client,
        patch(
            "homeassistant.components.nuheat.async_get_config_entry_implementation",
            AsyncMock(return_value=FakeOAuthImplementation()),
        ),
        patch.object(hass.config_entries, "async_forward_entry_setups", AsyncMock()),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id) is True
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data[CONF_TOKEN]["access_token"] == "rotated-access"
    assert entry.data[CONF_TOKEN]["refresh_token"] == "rotated-refresh"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (
            OAuth2TokenRequestReauthError(domain=DOMAIN, request_info=MagicMock()),
            ConfigEntryAuthFailed,
        ),
        (
            OAuth2TokenRequestTransientError(domain=DOMAIN, request_info=MagicMock()),
            ConfigEntryNotReady,
        ),
    ],
)
async def test_rejected_and_transient_refresh_tokens(
    hass: HomeAssistant, error: Exception, expected: type[Exception]
) -> None:
    """Test token refresh failures map to setup exceptions."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=oauth_data(),
        unique_id=ACCOUNT_SUBJECT,
        version=2,
    )
    entry.add_to_hass(hass)
    with (
        patch(
            "homeassistant.components.nuheat.async_get_config_entry_implementation",
            AsyncMock(return_value=FakeOAuthImplementation()),
        ),
        patch(
            "homeassistant.components.nuheat.OAuth2Session.async_ensure_token_valid",
            AsyncMock(side_effect=error),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id) is False

    assert entry.state is (
        ConfigEntryState.SETUP_ERROR
        if expected is ConfigEntryAuthFailed
        else ConfigEntryState.SETUP_RETRY
    )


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
