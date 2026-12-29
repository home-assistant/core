"""The tests for evohome's tokens, as stored in its config entry."""

from datetime import timedelta
from typing import Any, Final

from evohomeasync.auth import SZ_SESSION_ID, SZ_SESSION_ID_EXPIRES
from evohomeasync2.auth import (
    SZ_ACCESS_TOKEN,
    SZ_ACCESS_TOKEN_EXPIRES,
    SZ_REFRESH_TOKEN,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.evohome.const import DOMAIN
from homeassistant.components.evohome.storage import TokenManager
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .conftest import mock_evohome_api, setup_evohome
from .const import ACCESS_TOKEN, REFRESH_TOKEN, SESSION_ID

_TOKENS_BASE: Final[dict[str, str]] = {
    SZ_REFRESH_TOKEN: REFRESH_TOKEN,
    SZ_ACCESS_TOKEN: ACCESS_TOKEN,
    SZ_ACCESS_TOKEN_EXPIRES: (dt_util.utcnow() + timedelta(hours=1)).isoformat(),
}

TEST_TOKENS: Final = [
    pytest.param(_TOKENS_BASE, id="sans_session_id"),
    pytest.param(
        _TOKENS_BASE
        | {
            SZ_SESSION_ID: SESSION_ID,
            SZ_SESSION_ID_EXPIRES: (
                dt_util.utcnow() + timedelta(minutes=15)
            ).isoformat(),
        },
        id="with_session_id",
    ),
]


def _assert_new_tokens(tokens: dict[str, Any]) -> None:
    """Assert the tokens are those of a new token request."""
    assert tokens[SZ_REFRESH_TOKEN] == f"new_{REFRESH_TOKEN}"
    assert tokens[SZ_ACCESS_TOKEN] == f"new_{ACCESS_TOKEN}"
    assert (
        dt_util.parse_datetime(tokens[SZ_ACCESS_TOKEN_EXPIRES], raise_on_error=True)
        > dt_util.now()
    )


async def test_tokens_absent(hass: HomeAssistant, config: ConfigType) -> None:
    """Test new tokens are stored in the entry if it has none."""

    async for _ in setup_evohome(hass, config, install="minimal"):
        pass

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    _assert_new_tokens(entry.data[CONF_TOKEN])
    assert entry.data == config | {CONF_TOKEN: entry.data[CONF_TOKEN]}


@pytest.mark.parametrize("tokens", TEST_TOKENS)
async def test_tokens_valid(
    hass: HomeAssistant, config: ConfigType, tokens: dict[str, str]
) -> None:
    """Test the tokens of the entry are used while they are valid."""

    config[CONF_TOKEN] = tokens

    async for client in setup_evohome(hass, config, install="minimal"):
        token_manager = client.return_value._token_manager
        assert token_manager.access_token == ACCESS_TOKEN

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    stored = entry.data[CONF_TOKEN]
    assert stored[SZ_ACCESS_TOKEN] == ACCESS_TOKEN
    assert stored[SZ_REFRESH_TOKEN] == REFRESH_TOKEN
    assert stored[SZ_ACCESS_TOKEN_EXPIRES] == tokens[SZ_ACCESS_TOKEN_EXPIRES]
    # the setup also needs a session id
    assert stored[SZ_SESSION_ID] == tokens.get(SZ_SESSION_ID, f"new_{SESSION_ID}")


@pytest.mark.parametrize("tokens", TEST_TOKENS)
async def test_tokens_expired(
    hass: HomeAssistant, config: ConfigType, tokens: dict[str, str]
) -> None:
    """Test the tokens of the entry are replaced after they expire."""

    config[CONF_TOKEN] = tokens | {
        SZ_ACCESS_TOKEN_EXPIRES: (dt_util.utcnow() - timedelta(hours=1)).isoformat()
    }

    async for _ in setup_evohome(hass, config, install="minimal"):
        pass

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    _assert_new_tokens(entry.data[CONF_TOKEN])
    assert entry.data[CONF_TOKEN][SZ_SESSION_ID] == tokens.get(
        SZ_SESSION_ID, f"new_{SESSION_ID}"
    )


async def test_session_id_stored(
    hass: HomeAssistant, config: ConfigType, mock_config_entry: MockConfigEntry
) -> None:
    """Test a new session id is stored in the entry, only if there is an entry."""

    mock_config_entry.add_to_hass(hass)
    credentials = (config[CONF_USERNAME], config[CONF_PASSWORD])

    with mock_evohome_api("minimal"):
        token_manager = TokenManager(hass, *credentials)
        assert await token_manager.get_session_id() == f"new_{SESSION_ID}"
        assert mock_config_entry.data == config

        token_manager = TokenManager(hass, *credentials, mock_config_entry)
        assert await token_manager.get_session_id() == f"new_{SESSION_ID}"

    assert mock_config_entry.data[CONF_TOKEN][SZ_SESSION_ID] == f"new_{SESSION_ID}"
