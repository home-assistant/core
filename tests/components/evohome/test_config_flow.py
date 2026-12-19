"""The tests for the evohome config flow."""

from collections.abc import Awaitable, Callable
from copy import deepcopy
from typing import Any
from unittest.mock import AsyncMock, PropertyMock, patch

import evohomeasync2 as ec2
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.evohome.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.typing import ConfigType

from .conftest import create_config_entry, mock_evohome_api, user_id_fixture
from .const import CACHED_TOKENS, TOKEN_STORE_KEY, USER_ID, USERNAME

NEW_PASSWORD = "new_password"
NEW_USERNAME = "new_user@gmail.com"

FLOW_ERROR_TESTS = [
    pytest.param(
        ec2.BadUserCredentialsError("Bad credentials"),
        "invalid_auth",
        id="invalid_auth",
    ),
    pytest.param(
        ec2.ApiConnectionFailedError("Connection failed"),
        "cannot_connect",
        id="cannot_connect",
    ),
    pytest.param(
        ec2.ApiRateLimitExceededError("Rate limit exceeded"),
        "rate_limited",
        id="rate_limited",
    ),
    pytest.param(
        ec2.BadApiResponseError("Invalid response"),
        "cannot_connect",
        id="response_invalid",
    ),
    pytest.param(ValueError("Unexpected"), "unknown", id="unknown"),
]


async def test_user_flow(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    config: ConfigType,
    mock_token_request: AsyncMock,
) -> None:
    """Test the user step creates an entry, which sets up without logging in again."""

    # the flow must not use these
    hass_storage[TOKEN_STORE_KEY] = deepcopy(CACHED_TOKENS)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with mock_evohome_api("default"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], config
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == USERNAME
    assert result["data"] == config
    assert result["result"].unique_id == USER_ID
    assert result["result"].state is ConfigEntryState.LOADED

    assert (
        mock_token_request.call_count == 1
    )  # by the flow, as the setup used its tokens
    assert hass_storage[TOKEN_STORE_KEY]["data"]["username"] == USERNAME
    assert hass_storage[TOKEN_STORE_KEY] != CACHED_TOKENS


@pytest.mark.parametrize(("exception", "error"), FLOW_ERROR_TESTS)
async def test_user_flow_errors(
    hass: HomeAssistant,
    config: ConfigType,
    exception: Exception,
    error: str,
) -> None:
    """Test the user step shows an error by its reason, and can then recover."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    with patch.object(ec2.EvohomeClient, "setup", side_effect=exception):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], config
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    with mock_evohome_api("default"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], config
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_no_systems(hass: HomeAssistant, config: ConfigType) -> None:
    """Test the user step shows an error if no location has a TCS."""

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    with (
        mock_evohome_api("default"),
        patch.object(ec2.Location, "tcs", new_callable=PropertyMock, return_value=None),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], config
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_systems"}

    with mock_evohome_api("default"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], config
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("username", "logins"),
    [
        pytest.param(USERNAME, 0, id="same_username"),
        pytest.param(f"new_{USERNAME}", 1, id="same_user_id"),
    ],
)
async def test_user_flow_already_configured(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    config: ConfigType,
    mock_config_entry: MockConfigEntry,
    mock_token_request: AsyncMock,
    username: str,
    logins: int,
) -> None:
    """Test an account can't be set up twice, by its username or its user id."""

    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with mock_evohome_api("default"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], config | {CONF_USERNAME: username}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert mock_token_request.call_count == logins
    assert TOKEN_STORE_KEY not in hass_storage


async def test_user_flow_second_account(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    config: ConfigType,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test another account is set up beside the first, with its own token cache."""

    mock_config_entry.add_to_hass(hass)
    other_user_id = user_id_fixture("h157546")

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with (
        mock_evohome_api("h157546"),
        patch("homeassistant.components.evohome.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], config | {CONF_USERNAME: f"new_{USERNAME}"}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == other_user_id
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2
    assert f"{DOMAIN}.{other_user_id}" in hass_storage
    assert TOKEN_STORE_KEY not in hass_storage


async def test_reauth_flow(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    mock_token_request: AsyncMock,
) -> None:
    """Test a reauth updates the password, and reloads the entry with its tokens."""

    # the flow must not use these
    hass_storage[TOKEN_STORE_KEY] = deepcopy(CACHED_TOKENS)
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["username"] == USERNAME

    with mock_evohome_api("default"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: NEW_PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == {
        CONF_USERNAME: USERNAME,
        CONF_PASSWORD: NEW_PASSWORD,
    }
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert (
        mock_token_request.call_count == 1
    )  # by the flow, as the reload used its tokens
    assert hass_storage[TOKEN_STORE_KEY] != CACHED_TOKENS


@pytest.mark.parametrize(("exception", "error"), FLOW_ERROR_TESTS)
async def test_reauth_flow_errors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    error: str,
) -> None:
    """Test a reauth shows an error by its reason, and can then recover."""

    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)

    with patch.object(ec2.EvohomeClient, "setup", side_effect=exception):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: NEW_PASSWORD}
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    with mock_evohome_api("default"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: NEW_PASSWORD}
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


async def test_reconfigure_flow(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    mock_config_entry: MockConfigEntry,
    mock_token_request: AsyncMock,
) -> None:
    """Test a reconfigure updates the credentials and title, and reloads the entry.

    The entry is reloaded with the tokens of the flow.
    """

    # the flow must not use these
    hass_storage[TOKEN_STORE_KEY] = deepcopy(CACHED_TOKENS)
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    new_config = {CONF_USERNAME: NEW_USERNAME, CONF_PASSWORD: NEW_PASSWORD}

    with mock_evohome_api("default"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], new_config
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == new_config
    assert mock_config_entry.title == NEW_USERNAME
    assert mock_config_entry.state is ConfigEntryState.LOADED

    assert (
        mock_token_request.call_count == 1
    )  # by the flow, as the reload used its tokens
    assert hass_storage[TOKEN_STORE_KEY] != CACHED_TOKENS


@pytest.mark.parametrize(("exception", "error"), FLOW_ERROR_TESTS)
async def test_reconfigure_flow_errors(
    hass: HomeAssistant,
    config: ConfigType,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    error: str,
) -> None:
    """Test a reconfigure shows an error by its reason, and can then recover."""

    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    with patch.object(ec2.EvohomeClient, "setup", side_effect=exception):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], config
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    with mock_evohome_api("default"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], config
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"


@pytest.mark.parametrize(
    ("start_flow", "user_input"),
    [
        pytest.param(
            MockConfigEntry.start_reauth_flow,
            {CONF_PASSWORD: NEW_PASSWORD},
            id="reauth",
        ),
        pytest.param(
            MockConfigEntry.start_reconfigure_flow,
            {CONF_USERNAME: NEW_USERNAME, CONF_PASSWORD: NEW_PASSWORD},
            id="reconfigure",
        ),
    ],
)
async def test_flow_wrong_account(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    config: ConfigType,
    start_flow: Callable[[MockConfigEntry, HomeAssistant], Awaitable[ConfigFlowResult]],
    user_input: dict[str, str],
) -> None:
    """Test a reauth or reconfigure for another account aborts, and keeps the cache."""

    hass_storage[TOKEN_STORE_KEY] = deepcopy(CACHED_TOKENS)
    entry = create_config_entry(config, install="h157546")  # has another user id
    entry.add_to_hass(hass)

    result = await start_flow(entry, hass)

    with mock_evohome_api("default"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data == config
    assert hass_storage[TOKEN_STORE_KEY] == CACHED_TOKENS
