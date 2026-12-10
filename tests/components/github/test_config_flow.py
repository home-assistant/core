"""Test the GitHub config flow."""

import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from aiogithubapi import GitHubException
import pytest
from pytest_homeassistant.common import MockConfigEntry, load_json_object_fixture
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from yarl import URL

from homeassistant.components.github.const import (
    CLIENT_ID,
    CONF_REPOSITORY,
    DOMAIN,
    SUBENTRY_TYPE_REPOSITORY,
)
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.config_entry_oauth2_flow import (
    DEVICE_FLOW_DEFAULT_EXPIRES_IN,
)

from . import setup_integration

DEVICE_CODE_URL = "https://github.com/login/device/code"
TOKEN_URL = "https://github.com/login/oauth/access_token"
NEW_ACCESS_TOKEN = "gho_new"

DEVICE_RESPONSE = load_json_object_fixture("device_register.json", DOMAIN)
TOKEN_RESPONSE = load_json_object_fixture("device_activate.json", DOMAIN)


def _mock_endpoints(
    aioclient_mock: AiohttpClientMocker, token_responses: list[dict[str, Any]]
) -> None:
    """Mock the device code endpoint and answer the token polls in order."""
    aioclient_mock.post(DEVICE_CODE_URL, json=DEVICE_RESPONSE)
    pending = list(token_responses)

    async def _next_token_response(
        method: str, url: URL, data: dict[str, Any]
    ) -> AiohttpClientMockResponse:
        # GitHub answers pending polls and errors with HTTP 200
        return AiohttpClientMockResponse(method, url, json=pending.pop(0))

    aioclient_mock.post(TOKEN_URL, side_effect=_next_token_response)


@pytest.mark.usefixtures("current_request_with_host", "mock_setup_entry", "freezer")
async def test_full_user_flow(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    poll_sleep: list[float],
) -> None:
    """Test the device flow from the code to the config entry."""
    _mock_endpoints(
        aioclient_mock,
        [{"error": "authorization_pending"}, {"error": "slow_down"}, TOKEN_RESPONSE],
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "device_flow"
    assert result["description_placeholders"] == {
        "url": "https://github.com/login/device",
        "url_complete": "https://github.com/login/device",
        "code": "WDJB-MJHT",
    }

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == ""
    assert result["data"] == {
        "auth_implementation": DOMAIN,
        "token": {
            **TOKEN_RESPONSE,
            "expires_in": DEVICE_FLOW_DEFAULT_EXPIRES_IN,
            "expires_at": time.time() + DEVICE_FLOW_DEFAULT_EXPIRES_IN,
        },
    }
    # slow_down adds 5 seconds to the interval of 5
    assert poll_sleep == [5, 5, 10]
    assert aioclient_mock.mock_calls[0][2] == {"client_id": CLIENT_ID}
    assert aioclient_mock.mock_calls[1][2] == {
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        "device_code": DEVICE_RESPONSE["device_code"],
        "client_id": CLIENT_ID,
    }


@pytest.mark.parametrize(
    ("token_response", "reason"),
    [
        pytest.param(
            {"error": "access_denied"}, "user_rejected_authorize", id="denied"
        ),
        pytest.param({"error": "expired_token"}, "oauth_timeout", id="expired"),
        pytest.param(
            {"error": "incorrect_device_code"}, "oauth_error", id="unknown_error"
        ),
    ],
)
@pytest.mark.usefixtures("current_request_with_host", "poll_sleep")
async def test_flow_poll_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    token_response: dict[str, Any],
    reason: str,
) -> None:
    """Test the flow aborts when GitHub refuses the device code."""
    _mock_endpoints(aioclient_mock, [token_response])

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.SHOW_PROGRESS

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        pytest.param({"status": 500}, "oauth_failed", id="server_error"),
        pytest.param({"status": 401}, "oauth_unauthorized", id="unauthorized"),
        pytest.param(
            {"json": {"error": "unauthorized_client"}}, "oauth_error", id="invalid"
        ),
    ],
)
@pytest.mark.usefixtures("current_request_with_host")
async def test_flow_registration_error(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    response: dict[str, Any],
    reason: str,
) -> None:
    """Test the flow aborts when GitHub does not hand out a device code."""
    aioclient_mock.post(DEVICE_CODE_URL, **response)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.usefixtures("current_request_with_host", "mock_setup_entry", "poll_sleep")
async def test_reauth(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reauthentication stores the new token."""
    mock_config_entry.add_to_hass(hass)
    _mock_endpoints(
        aioclient_mock, [{**TOKEN_RESPONSE, "access_token": NEW_ACCESS_TOKEN}]
    )

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"] == {"name": "GitHub"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.SHOW_PROGRESS

    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data["auth_implementation"] == DOMAIN
    assert mock_config_entry.data["token"]["access_token"] == NEW_ACCESS_TOKEN


@pytest.mark.usefixtures("current_request_with_host", "poll_sleep")
async def test_reauth_loaded_entry(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    github_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reauthentication reloads a loaded entry through its update listener."""
    await setup_integration(hass, mock_config_entry)
    runtime_data = mock_config_entry.runtime_data
    _mock_endpoints(
        aioclient_mock, [{**TOKEN_RESPONSE, "access_token": NEW_ACCESS_TOKEN}]
    )

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data["token"]["access_token"] == NEW_ACCESS_TOKEN
    assert mock_config_entry.state is ConfigEntryState.LOADED
    assert mock_config_entry.runtime_data is not runtime_data


async def test_already_configured(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test we abort if already configured."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize("mock_subentries", [[]])
async def test_repository_subentry_flow(
    hass: HomeAssistant,
    github_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the repository subentry flow."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_REPOSITORY),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_REPOSITORY: "home-assistant/core"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_REPOSITORY: "home-assistant/core"}
    subentry = list(mock_config_entry.subentries.values())[0]
    assert subentry.unique_id == "home-assistant/core"


@pytest.mark.parametrize("mock_subentries", [[]])
async def test_repository_subentry_flow_repository_error(
    hass: HomeAssistant,
    github_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the repository subentry flow."""
    mock_config_entry.add_to_hass(hass)

    github_client.user.repos.side_effect = GitHubException()

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_REPOSITORY),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]

    schema = result["data_schema"]
    repositories = schema.schema[CONF_REPOSITORY]
    assert len(repositories.config["options"]) == 2

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_REPOSITORY: "home-assistant/core"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_REPOSITORY: "home-assistant/core"}


@pytest.mark.parametrize("mock_subentries", [[]])
async def test_repository_subentry_flow_no_repositories(
    hass: HomeAssistant,
    github_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the repository subentry flow."""
    mock_config_entry.add_to_hass(hass)

    github_client.user.repos.side_effect = [MagicMock(is_last_page=True, data=[])]
    github_client.user.starred.side_effect = [MagicMock(is_last_page=True, data=[])]

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_REPOSITORY),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]

    schema = result["data_schema"]
    repositories = schema.schema[CONF_REPOSITORY]
    assert len(repositories.config["options"]) == 2

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_REPOSITORY: "home-assistant/core"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_REPOSITORY: "home-assistant/core"}


async def test_repository_subentry_flow_omit_already_setup_repository(
    hass: HomeAssistant,
    github_client: AsyncMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the repository subentry flow."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.subentries.async_init(
        (mock_config_entry.entry_id, SUBENTRY_TYPE_REPOSITORY),
        context={"source": SOURCE_USER},
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert not result["errors"]

    schema = result["data_schema"]
    repositories = schema.schema[CONF_REPOSITORY]
    assert len(repositories.config["options"]) == 3

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {CONF_REPOSITORY: "esphome/esphome"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_REPOSITORY: "esphome/esphome"}
