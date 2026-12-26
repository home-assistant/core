"""Tests for the Sure Petcare integration setup."""

from datetime import timedelta
from unittest.mock import NonCallableMagicMock

import jwt
import pytest
from pytest_homeassistant.common import MockConfigEntry
from surepy.exceptions import SurePetcareAuthenticationError, SurePetcareError

from homeassistant.components.surepetcare.const import DOMAIN
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util


def _token(expires_in: timedelta) -> str:
    """Return a token that expires after the given time."""
    return jwt.encode(
        {"exp": int((dt_util.utcnow() + expires_in).timestamp())},
        "secret",
        algorithm="HS256",
    )


def _add_entry(hass: HomeAssistant, token: str) -> MockConfigEntry:
    """Add a config entry with the given token."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_USERNAME: "test-username",
            CONF_PASSWORD: "test-password",
            CONF_TOKEN: token,
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.mark.parametrize(
    "expires_in",
    [
        pytest.param(timedelta(days=-700), id="long_expired"),
        pytest.param(timedelta(days=-1), id="just_expired"),
        pytest.param(timedelta(days=6), id="expires_soon"),
    ],
)
async def test_expired_token_is_replaced(
    hass: HomeAssistant,
    surepetcare: NonCallableMagicMock,
    expires_in: timedelta,
) -> None:
    """Test an expired token is replaced and stored at setup."""
    new_token = _token(timedelta(days=365))
    surepetcare.get_token.return_value = new_token
    entry = _add_entry(hass, _token(expires_in))

    assert await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.LOADED
    surepetcare.get_token.assert_awaited_once()
    assert entry.data[CONF_TOKEN] == new_token


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(_token(timedelta(days=30)), id="valid"),
        pytest.param("not-a-jwt", id="no_expiry"),
        pytest.param(jwt.encode({"exp": "nan"}, "secret"), id="nan_expiry"),
        pytest.param(jwt.encode({"exp": 1e100}, "secret"), id="huge_expiry"),
        pytest.param(jwt.encode({"exp": -1e15}, "secret"), id="ancient_expiry"),
    ],
)
async def test_valid_token_is_kept(
    hass: HomeAssistant, surepetcare: NonCallableMagicMock, token: str
) -> None:
    """Test a valid token, or one without a readable expiry, is used as it is."""
    entry = _add_entry(hass, token)

    assert await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.LOADED
    surepetcare.get_token.assert_not_awaited()
    assert entry.data[CONF_TOKEN] == token


async def test_token_refresh_auth_failed(
    hass: HomeAssistant, surepetcare: NonCallableMagicMock
) -> None:
    """Test a failed login with an expired token starts a reauth flow."""
    surepetcare.get_token.side_effect = SurePetcareAuthenticationError
    entry = _add_entry(hass, _token(timedelta(days=-1)))

    assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH


async def test_token_refresh_connection_error(
    hass: HomeAssistant, surepetcare: NonCallableMagicMock
) -> None:
    """Test a connection error while refreshing the token retries setup."""
    surepetcare.get_token.side_effect = SurePetcareError
    entry = _add_entry(hass, _token(timedelta(days=-1)))

    assert not await hass.config_entries.async_setup(entry.entry_id)

    assert entry.state is ConfigEntryState.SETUP_RETRY
