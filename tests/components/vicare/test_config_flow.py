"""Test the ViCare config flow."""

from http import HTTPStatus
from typing import Any

from aiohttp import ClientError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from yarl import URL

from homeassistant.components.vicare.const import DOMAIN
from homeassistant.config_entries import SOURCE_DHCP, SOURCE_IGNORE, SOURCE_USER
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import config_entry_oauth2_flow, discovery_flow
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

from . import MOCK_MAC

pytestmark = pytest.mark.usefixtures("mock_setup_entry")

TOKEN_URL = "https://iam.viessmann-climatesolutions.com/idp/v3/token"
USER_DATA_URL = (
    "https://api.viessmann-climatesolutions.com/users/v1/users/me?sections=identity"
)
USER_ID = "mock-user-id"
USER_LOGIN_ID = "user@example.com"

DHCP_INFO = DhcpServiceInfo(
    ip="1.1.1.1",
    hostname="mock_hostname",
    macaddress=MOCK_MAC.lower().replace(":", ""),
)
DHCP_DISCOVERY_KEY = discovery_flow.DiscoveryKey(
    domain="dhcp", key=DHCP_INFO.macaddress, version=1
)


def _make_legacy_entry(
    mock_config_entry: MockConfigEntry, unique_id: str | None
) -> MockConfigEntry:
    """Return a config entry created before account IDs."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=unique_id,
        version=2,
        minor_version=1,
        data=dict(mock_config_entry.data),
    )


def _mock_user_response(
    aioclient_mock: AiohttpClientMocker,
    user_id: str = USER_ID,
    login_id: str = USER_LOGIN_ID,
) -> None:
    """Mock the Viessmann user data response."""
    aioclient_mock.get(
        USER_DATA_URL,
        json={"id": user_id, "loginId": login_id},
    )


async def _do_oauth_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    result: dict,
) -> dict:
    """Complete the OAuth2 flow from EXTERNAL_STEP to the next step."""
    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": "https://example.com/auth/external/callback",
        },
    )

    assert result["type"] is FlowResultType.EXTERNAL_STEP

    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?code=abcd&state={state}")
    assert resp.status == HTTPStatus.OK

    aioclient_mock.post(
        TOKEN_URL,
        json={
            "refresh_token": "mock-refresh-token",
            "access_token": "mock-access-token",
            "type": "Bearer",
            "expires_in": 60,
        },
    )

    return await hass.config_entries.flow.async_configure(result["flow_id"])


@pytest.mark.usefixtures("current_request_with_host")
async def test_full_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the full OAuth2 flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    assert result["type"] is FlowResultType.EXTERNAL_STEP
    assert "scope=IoT+User+offline_access" in result["url"]

    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == USER_LOGIN_ID
    assert result["result"].unique_id == USER_ID
    assert result["data"]["auth_implementation"] == DOMAIN
    assert result["data"]["token"]["access_token"] == "mock-access-token"


@pytest.mark.usefixtures("current_request_with_host")
async def test_second_account_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a second account can be configured."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    _mock_user_response(aioclient_mock, "second-user-id", "second@example.com")
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "second@example.com"
    assert result["result"].unique_id == "second-user-id"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


@pytest.mark.usefixtures("current_request_with_host")
async def test_duplicate_account_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that configuring the same account twice is rejected."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured_account"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.parametrize(
    "legacy_unique_id",
    [None, "ViCare", format_mac(MOCK_MAC)],
    ids=["no_unique_id", "legacy_name", "mac_unique_id"],
)
async def test_duplicate_legacy_account_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    legacy_unique_id: str | None,
) -> None:
    """Test that a legacy entry is detected as a duplicate account."""
    _make_legacy_entry(mock_config_entry, legacy_unique_id).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured_account"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.usefixtures("current_request_with_host")
async def test_second_account_with_legacy_entry_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that another account can be added next to a legacy entry."""
    _make_legacy_entry(mock_config_entry, None).add_to_hass(hass)
    responses = [
        {"id": "second-user-id", "loginId": "second@example.com"},
        {"id": USER_ID, "loginId": USER_LOGIN_ID},
    ]

    async def _user_data_response(
        method: str, url: URL, data: dict[str, Any] | None
    ) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(method, url, json=responses.pop(0))

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    aioclient_mock.get(USER_DATA_URL, side_effect=_user_data_response)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "second@example.com"
    assert result["result"].unique_id == "second-user-id"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.parametrize(
    ("error_response", "expected_reason"),
    [
        pytest.param(
            {"status": 403, "json": {}},
            "legacy_reconfigure_required",
            id="legacy_reconfigure_required",
        ),
        pytest.param(
            {"status": 429, "json": {}},
            "cannot_connect",
            id="rate_limited",
        ),
        pytest.param(
            {"status": 500, "json": {}},
            "cannot_connect",
            id="cannot_connect",
        ),
        pytest.param(
            {"status": 200, "json": {}},
            "unknown",
            id="invalid_user_data",
        ),
    ],
)
async def test_legacy_account_verification_error(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    error_response: dict[str, Any],
    expected_reason: str,
) -> None:
    """Test that setup stops when a legacy account cannot be verified."""
    _make_legacy_entry(mock_config_entry, None).add_to_hass(hass)
    responses = [
        {
            "status": 200,
            "json": {"id": "second-user-id", "loginId": "second@example.com"},
        },
        error_response,
    ]

    async def _user_data_response(
        method: str, url: URL, data: dict[str, Any] | None
    ) -> AiohttpClientMockResponse:
        response = responses.pop(0)
        return AiohttpClientMockResponse(
            method,
            url,
            status=response["status"],
            json=response["json"],
        )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    aioclient_mock.get(USER_DATA_URL, side_effect=_user_data_response)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == expected_reason
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.usefixtures("current_request_with_host")
async def test_legacy_entry_without_token_requires_reconfigure(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a legacy entry without a token must be reconfigured first."""
    entry = _make_legacy_entry(mock_config_entry, None)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TOKEN: {}})

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    _mock_user_response(aioclient_mock, "second-user-id", "second@example.com")
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "legacy_reconfigure_required"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.usefixtures("current_request_with_host")
async def test_legacy_entry_unknown_implementation_requires_reconfigure(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that a removed legacy OAuth implementation requires reconfigure."""
    entry = _make_legacy_entry(mock_config_entry, None)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "auth_implementation": "unknown"}
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    _mock_user_response(aioclient_mock, "second-user-id", "second@example.com")
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "legacy_reconfigure_required"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


@pytest.mark.usefixtures("current_request_with_host")
async def test_user_data_connection_error(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the flow when the user data request fails."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    aioclient_mock.get(USER_DATA_URL, exc=ClientError)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


@pytest.mark.usefixtures("current_request_with_host")
async def test_user_data_invalid_json(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the flow when user data is not valid JSON."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    aioclient_mock.get(
        USER_DATA_URL,
        text="not json",
        headers={"Content-Type": "application/json"},
    )
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


@pytest.mark.usefixtures("current_request_with_host")
async def test_user_data_missing_account_data(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test the flow when user data misses the account data."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )

    aioclient_mock.get(USER_DATA_URL, json={})
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown"


@pytest.mark.usefixtures("current_request_with_host")
async def test_reauth_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reauth flow."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    # User confirms, gets redirected to OAuth
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    # Should update existing entry
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert mock_config_entry.unique_id == USER_ID


@pytest.mark.usefixtures("current_request_with_host")
async def test_reauth_preserves_existing_data(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reauth preserves non-OAuth data."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"

    # Verify token is updated
    assert mock_config_entry.data["token"]["access_token"] == "mock-access-token"


@pytest.mark.usefixtures("current_request_with_host")
async def test_reauth_wrong_account(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reauth rejects authenticating with another account."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    _mock_user_response(aioclient_mock, "second-user-id", "second@example.com")
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert mock_config_entry.unique_id == USER_ID


@pytest.mark.usefixtures("current_request_with_host")
@pytest.mark.parametrize(
    "legacy_unique_id",
    [None, "ViCare", format_mac(MOCK_MAC)],
    ids=["no_unique_id", "legacy_name", "mac_unique_id"],
)
async def test_reauth_updates_legacy_unique_id(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    legacy_unique_id: str | None,
) -> None:
    """Test reauth adds the account unique ID to legacy entries."""
    entry = _make_legacy_entry(mock_config_entry, legacy_unique_id)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == USER_ID


@pytest.mark.usefixtures("current_request_with_host")
async def test_reauth_legacy_account_already_configured(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that legacy migration cannot duplicate an existing account entry."""
    mock_config_entry.add_to_hass(hass)
    entry = _make_legacy_entry(mock_config_entry, None)
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured_account"
    assert entry.unique_id is None


@pytest.mark.usefixtures("current_request_with_host")
async def test_reconfigure_updates_legacy_unique_id(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure adds the account unique ID to legacy entries."""
    entry = _make_legacy_entry(mock_config_entry, None)
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == USER_ID


@pytest.mark.usefixtures("current_request_with_host")
async def test_reauth_preserves_legacy_mac_discovery_key(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that reauth preserves DHCP rediscovery for a legacy MAC entry."""
    entry = _make_legacy_entry(mock_config_entry, format_mac(MOCK_MAC))
    entry.add_to_hass(hass)

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert DHCP_DISCOVERY_KEY in entry.discovery_keys["dhcp"]

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP, "discovery_key": DHCP_DISCOVERY_KEY},
        data=DHCP_INFO,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("current_request_with_host")
async def test_reconfigure_preserves_legacy_mac_discovery_key(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that reconfigure preserves DHCP rediscovery for a legacy MAC entry."""
    entry = _make_legacy_entry(mock_config_entry, format_mac(MOCK_MAC))
    entry.add_to_hass(hass)

    result = await entry.start_reconfigure_flow(hass)
    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert DHCP_DISCOVERY_KEY in entry.discovery_keys["dhcp"]

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP, "discovery_key": DHCP_DISCOVERY_KEY},
        data=DHCP_INFO,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("current_request_with_host")
async def test_reconfigure_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure flow updates the token of the existing entry."""
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        data={
            **mock_config_entry.data,
            "token": {"access_token": "old-access-token"},
        },
    )

    result = await mock_config_entry.start_reconfigure_flow(hass)
    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert mock_config_entry.data["auth_implementation"] == DOMAIN
    assert mock_config_entry.data["token"]["access_token"] == "mock-access-token"
    assert mock_config_entry.unique_id == USER_ID


@pytest.mark.usefixtures("current_request_with_host")
async def test_reconfigure_wrong_account(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reconfigure rejects authenticating with another account."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    _mock_user_response(aioclient_mock, "second-user-id", "second@example.com")
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert mock_config_entry.unique_id == USER_ID


@pytest.mark.usefixtures("current_request_with_host")
async def test_dhcp_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test we can setup from DHCP discovery."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP, "discovery_key": DHCP_DISCOVERY_KEY},
        data=DHCP_INFO,
    )

    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == USER_LOGIN_ID
    assert result["result"].unique_id == USER_ID


@pytest.mark.usefixtures("current_request_with_host")
async def test_dhcp_rediscovery_after_account_setup(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test that rediscovering a configured gateway does not restart OAuth."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP, "discovery_key": DHCP_DISCOVERY_KEY},
        data=DHCP_INFO,
    )

    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USER_ID

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP, "discovery_key": DHCP_DISCOVERY_KEY},
        data=DHCP_INFO,
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_dhcp_already_configured(hass: HomeAssistant) -> None:
    """Test that DHCP discovery of a legacy entry is rejected."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=format_mac(DHCP_INFO.macaddress),
        data={"auth_implementation": DOMAIN, "token": {"access_token": "test"}},
    )
    mock_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP, "discovery_key": DHCP_DISCOVERY_KEY},
        data=DHCP_INFO,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("current_request_with_host")
async def test_dhcp_ignored_gateway_does_not_block_other_gateway(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test that an ignored gateway is skipped during legacy verification."""
    MockConfigEntry(
        domain=DOMAIN,
        source=SOURCE_IGNORE,
        unique_id=format_mac("aabbccddeeff"),
        data={},
    ).add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP, "discovery_key": DHCP_DISCOVERY_KEY},
        data=DHCP_INFO,
    )

    _mock_user_response(aioclient_mock)
    result = await _do_oauth_flow(hass, hass_client_no_auth, aioclient_mock, result)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USER_ID


@pytest.mark.usefixtures("current_request_with_host")
async def test_dhcp_additional_account(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test that DHCP discovery can start when another account exists."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP, "discovery_key": DHCP_DISCOVERY_KEY},
        data=DHCP_INFO,
    )

    assert result["type"] is FlowResultType.EXTERNAL_STEP
