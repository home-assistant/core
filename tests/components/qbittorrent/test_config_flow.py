"""Test the qBittorrent config flow."""

from typing import Any

import pytest
from pytest_homeassistant.common import MockConfigEntry
from requests import PreparedRequest
from requests.exceptions import RequestException
import requests_mock

from homeassistant.components.qbittorrent.const import DOMAIN
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import (
    CONF_API_KEY,
    CONF_PASSWORD,
    CONF_SOURCE,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

VERSION_URL = "http://localhost:8080/api/v2/app/version"
LOGIN_URL = "http://localhost:8080/api/v2/auth/login"

pytestmark = pytest.mark.usefixtures("mock_setup_entry")

USER_INPUT = {
    CONF_URL: "http://localhost:8080",
    CONF_USERNAME: "user",
    CONF_PASSWORD: "pass",
    CONF_VERIFY_SSL: True,
}

API_KEY_INPUT = {
    CONF_URL: "http://localhost:8080",
    CONF_API_KEY: "qbt_test_key",
    CONF_VERIFY_SSL: True,
}

YAML_IMPORT = {
    CONF_URL: "http://localhost:8080",
    CONF_USERNAME: "user",
    CONF_PASSWORD: "pass",
}


async def test_flow_password_auth(
    hass: HomeAssistant, mock_api: requests_mock.Mocker
) -> None:
    """Test the user flow with a username and password."""
    # Open flow as USER and pick the username and password login
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={CONF_SOURCE: SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    assert result["menu_options"] == ["password_auth", "api_key_auth"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "password_auth"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "password_auth"

    # Test flow with connection failure, fail with cannot_connect
    with requests_mock.Mocker() as mock:
        mock.get(
            f"{USER_INPUT[CONF_URL]}/api/v2/app/preferences",
            exc=RequestException,
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "password_auth"
    assert result["errors"] == {"base": "cannot_connect"}

    # Test flow with wrong creds, fail with invalid_auth
    with requests_mock.Mocker() as mock:
        mock.head(USER_INPUT[CONF_URL])
        mock.post(
            f"{USER_INPUT[CONF_URL]}/api/v2/auth/login",
            text="Wrong username/password",
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "password_auth"
    assert result["errors"] == {"base": "invalid_auth"}

    # Test flow with proper input, succeed
    with requests_mock.Mocker() as mock:
        mock.head(USER_INPUT[CONF_URL])
        mock.post(
            f"{USER_INPUT[CONF_URL]}/api/v2/auth/login",
            text="Ok.",
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY

    assert result["data"] == {
        CONF_URL: "http://localhost:8080",
        CONF_USERNAME: "user",
        CONF_PASSWORD: "pass",
        CONF_VERIFY_SSL: True,
    }


async def test_flow_api_key_auth(hass: HomeAssistant) -> None:
    """Test the user flow with an API key."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={CONF_SOURCE: SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "api_key_auth"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "api_key_auth"
    assert result["errors"] == {}

    with requests_mock.Mocker() as mock:
        mock.head(API_KEY_INPUT[CONF_URL])
        mock.get(VERSION_URL, text="v5.3.1")
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], API_KEY_INPUT
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == API_KEY_INPUT
    assert mock.last_request.headers["Authorization"] == "Bearer qbt_test_key"


@pytest.mark.parametrize(
    ("response", "error"),
    [
        pytest.param({"status_code": 401}, "invalid_auth", id="unauthorized"),
        pytest.param({"status_code": 403}, "invalid_auth", id="forbidden"),
        pytest.param({"exc": RequestException}, "cannot_connect", id="unreachable"),
        pytest.param({"text": "<html></html>"}, "cannot_connect", id="other_server"),
        pytest.param(
            {"text": "version unavailable"}, "cannot_connect", id="not_a_version"
        ),
    ],
)
async def test_flow_api_key_auth_errors(
    hass: HomeAssistant, response: dict[str, Any], error: str
) -> None:
    """Test the API key flow shows an error and can be completed afterwards."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={CONF_SOURCE: SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "api_key_auth"}
    )

    with requests_mock.Mocker() as mock:
        mock.head(API_KEY_INPUT[CONF_URL])
        mock.get(VERSION_URL, **response)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], API_KEY_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "api_key_auth"
    assert result["errors"] == {"base": error}

    with requests_mock.Mocker() as mock:
        mock.head(API_KEY_INPUT[CONF_URL])
        mock.get(VERSION_URL, text="v5.3.1")
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], API_KEY_INPUT
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("step_id", "user_input"),
    [("password_auth", USER_INPUT), ("api_key_auth", API_KEY_INPUT)],
)
async def test_flow_user_already_configured(
    hass: HomeAssistant, step_id: str, user_input: dict[str, Any]
) -> None:
    """Test user initialized flow with duplicate server."""
    entry = MockConfigEntry(domain=DOMAIN, data=USER_INPUT)
    entry.add_to_hass(hass)

    # Open flow as USER and pick a login type
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={CONF_SOURCE: SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step_id}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id

    # Test flow with duplicate config
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.parametrize(
    ("entry_data", "step_id", "new_credentials", "sent_credentials"),
    [
        pytest.param(
            USER_INPUT,
            "reauth_password",
            {CONF_USERNAME: "new_user", CONF_PASSWORD: "new_pass"},
            "username=new_user&password=new_pass",
            id="password",
        ),
        pytest.param(
            API_KEY_INPUT,
            "reauth_api_key",
            {CONF_API_KEY: "qbt_new_key"},
            "Bearer qbt_new_key",
            id="api_key",
        ),
    ],
)
@pytest.mark.parametrize(
    ("response", "error"),
    [
        pytest.param({"status_code": 401}, "invalid_auth", id="unauthorized"),
        pytest.param({"status_code": 403}, "invalid_auth", id="forbidden"),
        pytest.param({"exc": RequestException}, "cannot_connect", id="unreachable"),
    ],
)
async def test_reauth(
    hass: HomeAssistant,
    entry_data: dict[str, Any],
    step_id: str,
    new_credentials: dict[str, str],
    sent_credentials: str,
    response: dict[str, Any],
    error: str,
) -> None:
    """Test new credentials are checked and stored, also after an error."""
    entry = MockConfigEntry(domain=DOMAIN, data=entry_data)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["description_placeholders"]["host"] == "localhost:8080"
    assert result["errors"] == {}

    with requests_mock.Mocker() as mock:
        mock.head(entry_data[CONF_URL])
        mock.get(VERSION_URL, **response)
        mock.post(LOGIN_URL, **response)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], new_credentials
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["errors"] == {"base": error}
    assert entry.data == entry_data

    def has_new_credentials(request: PreparedRequest) -> bool:
        return sent_credentials in (request.body, request.headers.get("Authorization"))

    # The old credentials match no mocked response, so they can't pass the check
    with requests_mock.Mocker() as mock:
        mock.head(entry_data[CONF_URL])
        mock.get(VERSION_URL, text="v5.3.1", additional_matcher=has_new_credentials)
        mock.post(LOGIN_URL, text="Ok.", additional_matcher=has_new_credentials)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], new_credentials
        )
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == {**entry_data, **new_credentials}
