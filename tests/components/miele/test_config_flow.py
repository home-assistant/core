"""Test the Miele config flow."""

from collections.abc import Generator
from unittest.mock import AsyncMock, Mock, patch

from pymiele import (
    OAUTH2_AUTHORIZE,
    OAUTH2_AUTHORIZE_NEW,
    OAUTH2_TOKEN,
    OAUTH2_TOKEN_NEW,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import ClientSessionGenerator

from homeassistant.components.cloud import (
    DATA_CLOUD,
    DOMAIN as CLOUD_DOMAIN,
    account_link,
)
from homeassistant.components.miele.const import CONF_DEVICE_SPECIFIC, DOMAIN
from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ImplementationUnavailableError
from homeassistant.helpers import config_entry_oauth2_flow

from .const import CLIENT_ID

REDIRECT_URL = "https://example.com/auth/external/callback"
DEVICE_SCOPE = "&scope=openid+mcs_thirdparty_read+mcs_thirdparty_write"

pytestmark = pytest.mark.usefixtures("mock_setup_entry")


@pytest.mark.parametrize(
    ("selection", "authorize_url", "token_url", "scope", "device_specific"),
    [
        pytest.param(
            {}, OAUTH2_AUTHORIZE_NEW, OAUTH2_TOKEN_NEW, DEVICE_SCOPE, True, id="default"
        ),
        pytest.param(
            {CONF_DEVICE_SPECIFIC: False},
            OAUTH2_AUTHORIZE,
            OAUTH2_TOKEN,
            "",
            False,
            id="legacy",
        ),
    ],
)
@pytest.mark.usefixtures("current_request_with_host")
async def test_full_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: Generator[AsyncMock],
    selection: dict[str, bool],
    authorize_url: str,
    token_url: str,
    scope: str,
    device_specific: bool,
) -> None:
    """Check full flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "provider"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], selection
    )
    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT_URL,
        },
    )

    assert result["url"] == (
        f"{authorize_url}?response_type=code&client_id={CLIENT_ID}"
        f"&redirect_uri={REDIRECT_URL}"
        f"&state={state}{scope}"
    )

    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == 200
    assert resp.headers["content-type"] == "text/html; charset=utf-8"

    aioclient_mock.post(
        token_url,
        json={
            "refresh_token": "mock-refresh-token",
            "access_token": "mock-access-token",
            "type": "Bearer",
            "expires_in": 60,
        },
    )

    assert result["type"] is FlowResultType.EXTERNAL_STEP
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].data.get(CONF_DEVICE_SPECIFIC, False) is device_specific
    assert result["result"].data["auth_implementation"] == DOMAIN
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.parametrize(
    ("provider", "authorize_url", "token_url", "scope"),
    [
        pytest.param({}, OAUTH2_AUTHORIZE, OAUTH2_TOKEN, "", id="existing"),
        pytest.param(
            {CONF_DEVICE_SPECIFIC: True},
            OAUTH2_AUTHORIZE_NEW,
            OAUTH2_TOKEN_NEW,
            DEVICE_SCOPE,
            id="device-specific",
        ),
    ],
)
@pytest.mark.usefixtures("current_request_with_host")
async def test_flow_reauth_abort(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    access_token: str,
    provider: dict[str, bool],
    authorize_url: str,
    token_url: str,
    scope: str,
) -> None:
    """Test reauth step with correct params."""

    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, **provider}
    )
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1

    # Reauth must reuse the saved credentials even when Link is also available.
    config_entry_oauth2_flow.async_register_implementation(
        hass, DOMAIN, account_link.CloudOAuth2Implementation(hass, DOMAIN)
    )
    result = await mock_config_entry.start_reauth_flow(hass)

    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["step_id"] == "auth"

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT_URL,
        },
    )
    assert result["url"] == (
        f"{authorize_url}?response_type=code&client_id={CLIENT_ID}"
        f"&redirect_uri={REDIRECT_URL}"
        f"&state={state}{scope}"
    )

    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == 200
    assert resp.headers["content-type"] == "text/html; charset=utf-8"

    aioclient_mock.post(
        token_url,
        json={
            "refresh_token": "updated-refresh-token",
            "access_token": access_token,
            "type": "Bearer",
            "expires_in": "60",
        },
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    await hass.async_block_till_done()

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "reauth_successful"
    assert mock_config_entry.data.get(CONF_DEVICE_SPECIFIC) == provider.get(
        CONF_DEVICE_SPECIFIC
    )

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(ImplementationUnavailableError(), id="unavailable"),
        pytest.param(None, id="missing"),
    ],
)
@pytest.mark.usefixtures("current_request_with_host")
async def test_reauth_without_saved_implementation(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    error: ImplementationUnavailableError | None,
) -> None:
    """Do not switch a Link entry to personal credentials during reauth."""
    original = {**mock_config_entry.data, "auth_implementation": CLOUD_DOMAIN}
    hass.config_entries.async_update_entry(mock_config_entry, data=original)
    config_entry_oauth2_flow.async_add_implementation_provider(
        hass, CLOUD_DOMAIN, AsyncMock(return_value=[], side_effect=error)
    )
    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_provider_unavailable"
    assert mock_config_entry.data == original


@pytest.mark.parametrize(
    ("provider", "selection", "authorize_url", "token_url", "scope", "device_specific"),
    [
        pytest.param(
            {}, {}, OAUTH2_AUTHORIZE, OAUTH2_TOKEN, "", False, id="keep-legacy"
        ),
        pytest.param(
            {},
            {CONF_DEVICE_SPECIFIC: True},
            OAUTH2_AUTHORIZE_NEW,
            OAUTH2_TOKEN_NEW,
            DEVICE_SCOPE,
            True,
            id="switch-to-device-specific",
        ),
        pytest.param(
            {CONF_DEVICE_SPECIFIC: True},
            {},
            OAUTH2_AUTHORIZE_NEW,
            OAUTH2_TOKEN_NEW,
            DEVICE_SCOPE,
            True,
            id="keep-device-specific",
        ),
        pytest.param(
            {CONF_DEVICE_SPECIFIC: True},
            {CONF_DEVICE_SPECIFIC: False},
            OAUTH2_AUTHORIZE,
            OAUTH2_TOKEN,
            "",
            False,
            id="switch-to-legacy",
        ),
    ],
)
@pytest.mark.usefixtures("current_request_with_host")
async def test_flow_reconfigure_abort(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    access_token: str,
    provider: dict[str, bool],
    selection: dict[str, bool],
    authorize_url: str,
    token_url: str,
    scope: str,
    device_specific: bool,
) -> None:
    """Test reconfigure step with correct params."""

    hass.config_entries.async_update_entry(
        mock_config_entry, data={**mock_config_entry.data, **provider}
    )
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "provider"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], selection
    )

    assert result["step_id"] == "auth"

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT_URL,
        },
    )
    assert result["url"] == (
        f"{authorize_url}?response_type=code&client_id={CLIENT_ID}"
        f"&redirect_uri={REDIRECT_URL}"
        f"&state={state}{scope}"
    )

    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == 200
    assert resp.headers["content-type"] == "text/html; charset=utf-8"

    aioclient_mock.post(
        token_url,
        json={
            "refresh_token": "updated-refresh-token",
            "access_token": access_token,
            "type": "Bearer",
            "expires_in": "60",
        },
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    await hass.async_block_till_done()

    assert result.get("type") is FlowResultType.ABORT
    assert result.get("reason") == "reconfigure_successful"
    assert mock_config_entry.data.get(CONF_DEVICE_SPECIFIC, False) is device_specific

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.usefixtures("current_request_with_host")
async def test_zeroconf_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: Generator[AsyncMock],
) -> None:
    """Test zeroconf flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "oauth_discovery"
    assert not result["errors"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {},
    )

    assert result["step_id"] == "provider"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_SPECIFIC: False}
    )

    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": REDIRECT_URL,
        },
    )

    assert result["url"] == (
        f"{OAUTH2_AUTHORIZE}?response_type=code&client_id={CLIENT_ID}"
        f"&redirect_uri={REDIRECT_URL}"
        f"&state={state}"
    )

    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == 200
    assert resp.headers["content-type"] == "text/html; charset=utf-8"

    aioclient_mock.post(
        OAUTH2_TOKEN,
        json={
            "refresh_token": "mock-refresh-token",
            "access_token": "mock-access-token",
            "type": "Bearer",
            "expires_in": 60,
        },
    )

    assert result.get("type") is FlowResultType.EXTERNAL_STEP

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert len(mock_setup_entry.mock_calls) == 1
    assert result["type"] is FlowResultType.CREATE_ENTRY

    config_entry = result["result"]
    assert config_entry.domain == "miele"


@pytest.mark.parametrize(
    ("callback", "status", "token", "reason"),
    [
        pytest.param(
            "error=access_denied", 200, None, "user_rejected_authorize", id="denied"
        ),
        pytest.param(
            "code=abcd", 503, None, "oauth_failed", id="token-service-unavailable"
        ),
        pytest.param(
            "code=abcd",
            200,
            {"expires_in": 3600, "refresh_token": "refresh"},
            "oauth_error",
            id="missing-access-token",
        ),
        pytest.param(
            "code=abcd",
            200,
            {"expires_in": 3600, "access_token": " ", "refresh_token": "refresh"},
            "oauth_error",
            id="blank-access-token",
        ),
        pytest.param(
            "code=abcd",
            200,
            {"expires_in": 3600, "access_token": 123, "refresh_token": "refresh"},
            "oauth_error",
            id="non-string-access-token",
        ),
        pytest.param(
            "code=abcd",
            200,
            {"expires_in": 3600, "access_token": "access"},
            "oauth_error",
            id="missing-refresh-token",
        ),
        pytest.param(
            "code=abcd",
            200,
            {"expires_in": 3600, "access_token": "access", "refresh_token": ""},
            "oauth_error",
            id="empty-refresh-token",
        ),
    ],
)
@pytest.mark.usefixtures("current_request_with_host")
async def test_reconfigure_failed(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    mock_config_entry: MockConfigEntry,
    aioclient_mock: AiohttpClientMocker,
    callback: str,
    status: int,
    token: dict[str, str | int] | None,
    reason: str,
) -> None:
    """Keep the original grant if switching providers fails."""
    aioclient_mock.post(OAUTH2_TOKEN_NEW, status=status, json=token)
    original = dict(mock_config_entry.data)
    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_SPECIFIC: True}
    )
    state = config_entry_oauth2_flow._encode_jwt(
        hass, {"flow_id": result["flow_id"], "redirect_uri": REDIRECT_URL}
    )
    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?{callback}&state={state}")
    assert resp.status == 200
    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["reason"] == reason
    assert mock_config_entry.data == original


@pytest.mark.usefixtures("current_request_with_host")
async def test_home_assistant_link(hass: HomeAssistant) -> None:
    """Leave the provider and scopes for shared credentials to Home Assistant Link."""
    hass.data[DATA_CLOUD] = Mock()
    config_entry_oauth2_flow.async_register_implementation(
        hass, DOMAIN, account_link.CloudOAuth2Implementation(hass, DOMAIN)
    )
    url = "https://example.com/shared-login"
    helper = Mock(
        async_get_authorize_url=AsyncMock(return_value=url),
        async_get_tokens=AsyncMock(side_effect=TimeoutError),
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "pick_implementation"
    with patch(
        "hass_nabucasa.account_link.AuthorizeAccountHelper", return_value=helper
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"implementation": CLOUD_DOMAIN}
        )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    assert result["url"] == url
