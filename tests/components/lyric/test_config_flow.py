"""Test the Honeywell Lyric config flow."""

from collections.abc import Generator
from http import HTTPStatus
from typing import Any
from unittest.mock import AsyncMock, patch

from aiohttp import ClientConnectionError
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)
from pytest_homeassistant.typing import ClientSessionGenerator
from yarl import URL

from homeassistant import config_entries
from homeassistant.components.application_credentials import (
    ClientCredential,
    async_import_client_credential,
)
from homeassistant.components.lyric.const import DOMAIN, OAUTH2_AUTHORIZE, OAUTH2_TOKEN
from homeassistant.config_entries import (
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigFlowResult,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.setup import async_setup_component

from .conftest import location_json, user_json

CLIENT_ID = "mock-client-id"
CLIENT_SECRET = "mock-client-secret"

LOCATIONS_URL = "https://api.honeywellhome.com/v2/locations"

ACCOUNT_ID = 1001
OTHER_ACCOUNT_ID = 1002

ACCOUNT_LOCATIONS = [
    location_json(
        1, [], [user_json(OTHER_ACCOUNT_ID, False), user_json(ACCOUNT_ID, True)]
    )
]
OTHER_ACCOUNT_LOCATIONS = [
    location_json(
        1, [], [user_json(OTHER_ACCOUNT_ID, True), user_json(ACCOUNT_ID, False)]
    )
]
NO_CURRENT_USER_LOCATIONS = [location_json(1, [], [user_json(ACCOUNT_ID, False)])]

DHCP_DISCOVERY = DhcpServiceInfo(
    ip="192.0.2.10", hostname="lyric-123456", macaddress="48a2e6123456"
)


@pytest.fixture
async def mock_impl(hass: HomeAssistant) -> None:
    """Mock implementation."""
    await async_setup_component(hass, "application_credentials", {})
    await hass.async_block_till_done()

    await async_import_client_credential(
        hass, DOMAIN, ClientCredential(CLIENT_ID, CLIENT_SECRET), "cred"
    )


@pytest.fixture
def mock_setup_entry() -> Generator[AsyncMock]:
    """Mock setting up and unloading config entries."""
    with (
        patch(
            "homeassistant.components.lyric.async_setup_entry", return_value=None
        ) as mock_setup,
        patch("homeassistant.components.lyric.async_unload_entry", return_value=None),
    ):
        yield mock_setup


def create_entry(unique_id: str, access_token: str) -> MockConfigEntry:
    """Return a config entry for an account."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=unique_id,
        data={"auth_implementation": "cred", "token": {"access_token": access_token}},
    )


async def async_sign_in(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    flow_id: str,
    locations_response: dict[str, Any],
    access_token: str = "mock-access-token",
    *,
    callback_query: str = "code=abcd",
    token_response: dict[str, Any] | None = None,
) -> ConfigFlowResult:
    """Sign in at Honeywell and finish the flow."""
    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": flow_id,
            "redirect_uri": "https://example.com/auth/external/callback",
        },
    )
    client = await hass_client_no_auth()
    resp = await client.get(f"/auth/external/callback?{callback_query}&state={state}")
    assert resp.status == HTTPStatus.OK
    assert resp.headers["content-type"] == "text/html; charset=utf-8"

    if token_response is None:
        token_response = {
            "json": {
                "refresh_token": "mock-refresh-token",
                "access_token": access_token,
                "type": "Bearer",
                "expires_in": 60,
            }
        }
    aioclient_mock.clear_requests()
    aioclient_mock.post(OAUTH2_TOKEN, **token_response)
    aioclient_mock.get(f"{LOCATIONS_URL}?apikey={CLIENT_ID}", **locations_response)

    result = await hass.config_entries.flow.async_configure(flow_id)
    await hass.async_block_till_done()
    return result


async def async_add_account(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    locations_response: dict[str, Any],
    access_token: str = "mock-access-token",
    *,
    callback_query: str = "code=abcd",
    token_response: dict[str, Any] | None = None,
) -> ConfigFlowResult:
    """Add an account from the user step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    return await async_sign_in(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        result["flow_id"],
        locations_response,
        access_token,
        callback_query=callback_query,
        token_response=token_response,
    )


async def test_abort_if_no_configuration(hass: HomeAssistant) -> None:
    """Check flow abort when no configuration."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "missing_credentials"


@pytest.mark.usefixtures("current_request_with_host", "mock_impl")
async def test_full_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: AsyncMock,
) -> None:
    """Check full flow."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    state = config_entry_oauth2_flow._encode_jwt(
        hass,
        {
            "flow_id": result["flow_id"],
            "redirect_uri": "https://example.com/auth/external/callback",
        },
    )

    assert result["type"] is FlowResultType.EXTERNAL_STEP
    assert result["url"] == (
        f"{OAUTH2_AUTHORIZE}?response_type=code&client_id={CLIENT_ID}"
        "&redirect_uri=https://example.com/auth/external/callback"
        f"&state={state}&appSelect=1"
    )

    result = await async_sign_in(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        result["flow_id"],
        {"json": ACCOUNT_LOCATIONS},
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Lyric"
    assert result["result"].unique_id == str(ACCOUNT_ID)
    assert result["data"]["auth_implementation"] == "cred"

    result["data"]["token"].pop("expires_at")
    assert result["data"]["token"] == {
        "refresh_token": "mock-refresh-token",
        "access_token": "mock-access-token",
        "type": "Bearer",
        "expires_in": 60,
    }

    assert DOMAIN in hass.config.components
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is ConfigEntryState.LOADED

    assert len(hass.config_entries.async_entries(DOMAIN)) == 1
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("current_request_with_host", "mock_impl", "mock_setup_entry")
async def test_discovery(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test adding an account after a thermostat is discovered."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "oauth_discovery"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.EXTERNAL_STEP

    result = await async_sign_in(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        result["flow_id"],
        {"json": ACCOUNT_LOCATIONS},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Lyric"
    assert result["result"].unique_id == str(ACCOUNT_ID)
    assert result["data"]["auth_implementation"] == "cred"
    assert result["data"]["token"]["access_token"] == "mock-access-token"


@pytest.mark.usefixtures("mock_impl")
async def test_discovery_already_configured(hass: HomeAssistant) -> None:
    """Test a discovered thermostat is not offered when an account is set up."""
    create_entry(str(ACCOUNT_ID), "mock-access-token").add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_DHCP},
        data=DHCP_DISCOVERY,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("current_request_with_host", "mock_impl", "mock_setup_entry")
@pytest.mark.parametrize(
    ("locations", "unique_id", "second_reason"),
    [
        pytest.param(
            [
                location_json(1, [], [user_json(OTHER_ACCOUNT_ID, False)]),
                location_json(2, [], [user_json(ACCOUNT_ID, True)]),
            ],
            str(ACCOUNT_ID),
            "already_configured",
            id="current_user_in_second_location",
        ),
        pytest.param(
            NO_CURRENT_USER_LOCATIONS,
            DOMAIN,
            "existing_entry_unidentified",
            id="no_current_user",
        ),
        pytest.param(
            [location_json(1, [], [{"userID": ACCOUNT_ID}])],
            DOMAIN,
            "existing_entry_unidentified",
            id="current_user_flag_missing",
        ),
        pytest.param(
            [location_json(1, [], [{"isCurrentUser": True}])],
            DOMAIN,
            "existing_entry_unidentified",
            id="current_user_without_id",
        ),
        pytest.param(
            [location_json(1, [])],
            DOMAIN,
            "existing_entry_unidentified",
            id="no_users",
        ),
    ],
)
async def test_account_id(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    locations: list[dict[str, Any]],
    unique_id: str,
    second_reason: str,
) -> None:
    """Test which ID an account gets, and that it can only be added once."""
    result = await async_add_account(
        hass, hass_client_no_auth, aioclient_mock, {"json": locations}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == unique_id

    result = await async_add_account(
        hass, hass_client_no_auth, aioclient_mock, {"json": locations}, "second-token"
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == second_reason

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    assert entries[0].data["token"]["access_token"] == "mock-access-token"


@pytest.mark.usefixtures("current_request_with_host", "mock_impl")
async def test_two_accounts(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test a second account is added beside the first one."""
    result = await async_add_account(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        {"json": ACCOUNT_LOCATIONS},
        "first-token",
    )
    first_entry = result["result"]
    first_data = dict(first_entry.data)

    result = await async_add_account(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        {"json": OTHER_ACCOUNT_LOCATIONS},
        "second-token",
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    second_entry = result["result"]
    assert second_entry.unique_id == str(OTHER_ACCOUNT_ID)
    assert second_entry.data["token"]["access_token"] == "second-token"
    # The locations are asked for with the token of the account being added
    assert aioclient_mock.mock_calls[-1][3]["Authorization"] == "Bearer second-token"

    assert first_entry.unique_id == str(ACCOUNT_ID)
    assert first_entry.data == first_data
    assert first_entry.data["token"]["access_token"] == "first-token"
    # Once for each entry, so the first one was not reloaded
    assert len(mock_setup_entry.mock_calls) == 2


@pytest.mark.usefixtures("current_request_with_host", "mock_impl")
@pytest.mark.parametrize(
    ("setup_error", "state"),
    [
        pytest.param(ConfigEntryNotReady, ConfigEntryState.SETUP_RETRY, id="retrying"),
        pytest.param(
            ConfigEntryAuthFailed, ConfigEntryState.SETUP_ERROR, id="needs_sign_in"
        ),
    ],
)
async def test_add_account_while_old_entry_is_not_loaded(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: AsyncMock,
    setup_error: type[Exception],
    state: ConfigEntryState,
) -> None:
    """Test adding an account waits until signing in again fixes the old entry."""
    old_entry = create_entry(DOMAIN, "old-token")
    old_entry.add_to_hass(hass)
    mock_setup_entry.side_effect = setup_error
    await hass.config_entries.async_setup(old_entry.entry_id)
    await hass.async_block_till_done()
    assert old_entry.state is state

    result = await async_add_account(
        hass, hass_client_no_auth, aioclient_mock, {"json": ACCOUNT_LOCATIONS}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "existing_entry_unidentified"
    assert hass.config_entries.async_entries(DOMAIN) == [old_entry]

    mock_setup_entry.side_effect = None
    result = await old_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await async_sign_in(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        result["flow_id"],
        {"json": ACCOUNT_LOCATIONS},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert old_entry.state is ConfigEntryState.LOADED
    assert old_entry.unique_id == str(ACCOUNT_ID)

    # An entry with its account's ID can be told apart without being loaded
    assert await hass.config_entries.async_unload(old_entry.entry_id)
    assert old_entry.state is ConfigEntryState.NOT_LOADED

    result = await async_add_account(
        hass, hass_client_no_auth, aioclient_mock, {"json": OTHER_ACCOUNT_LOCATIONS}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == str(OTHER_ACCOUNT_ID)


@pytest.mark.usefixtures("current_request_with_host", "mock_impl", "mock_setup_entry")
@pytest.mark.parametrize(
    ("entry_options", "result_type", "reason", "unique_ids"),
    [
        pytest.param(
            {},
            FlowResultType.ABORT,
            "existing_entry_unidentified",
            [DOMAIN],
            id="loaded",
        ),
        pytest.param(
            {"disabled_by": ConfigEntryDisabler.USER},
            FlowResultType.ABORT,
            "existing_entry_unidentified",
            [DOMAIN],
            id="disabled",
        ),
        pytest.param(
            {"source": config_entries.SOURCE_IGNORE},
            FlowResultType.CREATE_ENTRY,
            None,
            [DOMAIN, str(ACCOUNT_ID)],
            id="ignored",
        ),
    ],
)
async def test_add_account_beside_old_entry(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    entry_options: dict[str, Any],
    result_type: FlowResultType,
    reason: str | None,
    unique_ids: list[str],
) -> None:
    """Test an account is only added beside an entry with the old ID if it is ignored."""
    old_entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, **entry_options)
    old_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(old_entry.entry_id)
    await hass.async_block_till_done()

    result = await async_add_account(
        hass, hass_client_no_auth, aioclient_mock, {"json": ACCOUNT_LOCATIONS}
    )
    assert result["type"] is result_type
    assert result.get("reason") == reason
    assert [
        entry.unique_id for entry in hass.config_entries.async_entries(DOMAIN)
    ] == unique_ids


@pytest.mark.usefixtures("current_request_with_host", "mock_impl", "mock_setup_entry")
async def test_old_entry_appears_while_adding_account(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test an entry with the old ID added during the request for the locations."""
    old_entry = create_entry(DOMAIN, "old-token")

    async def add_old_entry(
        method: str, url: URL, data: Any
    ) -> AiohttpClientMockResponse:
        """Add the entry before the locations are returned."""
        old_entry.add_to_hass(hass)
        return AiohttpClientMockResponse(method, url, json=ACCOUNT_LOCATIONS)

    result = await async_add_account(
        hass, hass_client_no_auth, aioclient_mock, {"side_effect": add_old_entry}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "existing_entry_unidentified"
    assert hass.config_entries.async_entries(DOMAIN) == [old_entry]


@pytest.mark.usefixtures("current_request_with_host", "mock_impl", "mock_setup_entry")
async def test_add_unknown_account_beside_another_entry(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test an account is refused beside another entry until it has a current user."""
    entry = create_entry(str(ACCOUNT_ID), "old-token")
    entry.add_to_hass(hass)

    result = await async_add_account(
        hass, hass_client_no_auth, aioclient_mock, {"json": NO_CURRENT_USER_LOCATIONS}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unknown_account"
    assert hass.config_entries.async_entries(DOMAIN) == [entry]
    assert entry.data["token"]["access_token"] == "old-token"

    result = await async_add_account(
        hass, hass_client_no_auth, aioclient_mock, {"json": OTHER_ACCOUNT_LOCATIONS}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == str(OTHER_ACCOUNT_ID)


@pytest.mark.usefixtures("current_request_with_host", "mock_impl", "mock_setup_entry")
@pytest.mark.parametrize(
    ("callback_query", "token_response", "reason"),
    [
        pytest.param(
            "code=abcd",
            {"status": HTTPStatus.INTERNAL_SERVER_ERROR, "json": {}},
            "oauth_failed",
            id="error_answer",
        ),
        # Not oauth_unauthorized: Lyric's own token request raises a plain HTTP error
        pytest.param(
            "code=abcd",
            {"status": HTTPStatus.UNAUTHORIZED, "json": {}},
            "oauth_failed",
            id="unauthorized",
        ),
        pytest.param("code=abcd", {"exc": TimeoutError}, "oauth_timeout", id="timeout"),
        pytest.param(
            "code=abcd",
            {"exc": ClientConnectionError},
            "oauth_failed",
            id="connection_error",
        ),
        pytest.param(
            "error=access_denied", None, "user_rejected_authorize", id="access_refused"
        ),
    ],
)
async def test_sign_in_error_and_recover(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    callback_query: str,
    token_response: dict[str, Any] | None,
    reason: str,
) -> None:
    """Test a failed sign-in, and adding the account on a second try."""
    result = await async_add_account(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        {"json": ACCOUNT_LOCATIONS},
        callback_query=callback_query,
        token_response=token_response,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert not hass.config_entries.async_entries(DOMAIN)

    result = await async_add_account(
        hass, hass_client_no_auth, aioclient_mock, {"json": ACCOUNT_LOCATIONS}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == str(ACCOUNT_ID)


@pytest.mark.usefixtures("current_request_with_host", "mock_impl", "mock_setup_entry")
@pytest.mark.parametrize(
    ("locations_response", "reason"),
    [
        pytest.param({"exc": TimeoutError}, "cannot_connect", id="timeout"),
        pytest.param(
            {"exc": ClientConnectionError}, "cannot_connect", id="connection_error"
        ),
        pytest.param(
            {"status": HTTPStatus.INTERNAL_SERVER_ERROR, "json": {}},
            "cannot_connect",
            id="error_answer",
        ),
        pytest.param(
            {"status": HTTPStatus.UNAUTHORIZED, "json": {}},
            "invalid_auth",
            id="unauthorized",
        ),
        pytest.param(
            {"status": HTTPStatus.BAD_GATEWAY, "text": "<html></html>"},
            "cannot_connect",
            id="answer_is_not_json",
        ),
        pytest.param({"json": []}, "no_locations", id="no_locations"),
    ],
)
async def test_locations_error_and_recover(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    caplog: pytest.LogCaptureFixture,
    locations_response: dict[str, Any],
    reason: str,
) -> None:
    """Test a failed request for the locations, without secrets in the log."""
    result = await async_add_account(
        hass, hass_client_no_auth, aioclient_mock, locations_response
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert not hass.config_entries.async_entries(DOMAIN)
    assert "mock-access-token" not in caplog.text
    assert CLIENT_ID not in caplog.text

    result = await async_add_account(
        hass, hass_client_no_auth, aioclient_mock, {"json": ACCOUNT_LOCATIONS}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == str(ACCOUNT_ID)


@pytest.mark.usefixtures("current_request_with_host", "mock_impl")
@pytest.mark.parametrize(
    (
        "unique_id",
        "locations",
        "reason",
        "expected_unique_id",
        "expected_token",
        "reloads",
    ),
    [
        pytest.param(
            str(ACCOUNT_ID),
            ACCOUNT_LOCATIONS,
            "reauth_successful",
            str(ACCOUNT_ID),
            "new-token",
            1,
            id="same_account",
        ),
        pytest.param(
            str(ACCOUNT_ID),
            OTHER_ACCOUNT_LOCATIONS,
            "wrong_account",
            str(ACCOUNT_ID),
            "old-token",
            0,
            id="another_account",
        ),
        pytest.param(
            str(ACCOUNT_ID),
            NO_CURRENT_USER_LOCATIONS,
            "unknown_account",
            str(ACCOUNT_ID),
            "old-token",
            0,
            id="no_current_user",
        ),
        pytest.param(
            DOMAIN,
            ACCOUNT_LOCATIONS,
            "reauth_successful",
            str(ACCOUNT_ID),
            "new-token",
            1,
            id="old_id",
        ),
        pytest.param(
            DOMAIN,
            OTHER_ACCOUNT_LOCATIONS,
            "already_configured",
            DOMAIN,
            "old-token",
            0,
            id="old_id_and_account_already_added",
        ),
        pytest.param(
            DOMAIN,
            NO_CURRENT_USER_LOCATIONS,
            "unknown_account",
            DOMAIN,
            "old-token",
            0,
            id="old_id_and_no_current_user",
        ),
    ],
)
async def test_reauthentication_flow(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: AsyncMock,
    unique_id: str,
    locations: list[dict[str, Any]],
    reason: str,
    expected_unique_id: str,
    expected_token: str,
    reloads: int,
) -> None:
    """Test signing in again only changes the entry that asked for it."""
    entry = create_entry(unique_id, "old-token")
    entry.add_to_hass(hass)
    other_entry = create_entry(str(OTHER_ACCOUNT_ID), "other-token")
    other_entry.add_to_hass(hass)
    # Setting up the first entry also sets up the other one
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert other_entry.state is ConfigEntryState.LOADED
    mock_setup_entry.reset_mock()

    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await async_sign_in(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        result["flow_id"],
        {"json": locations},
        "new-token",
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert entry.unique_id == expected_unique_id
    assert entry.data["token"]["access_token"] == expected_token
    assert other_entry.unique_id == str(OTHER_ACCOUNT_ID)
    assert other_entry.data["token"]["access_token"] == "other-token"
    assert len(mock_setup_entry.mock_calls) == reloads


@pytest.mark.usefixtures("current_request_with_host", "mock_impl")
async def test_reauthenticate_only_entry_with_unknown_account(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test an account without a current user can sign in again as the only entry."""
    entry = create_entry(DOMAIN, "old-token")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    mock_setup_entry.reset_mock()

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await async_sign_in(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        result["flow_id"],
        {"json": NO_CURRENT_USER_LOCATIONS},
        "new-token",
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == DOMAIN
    assert entry.data["token"]["access_token"] == "new-token"
    assert len(mock_setup_entry.mock_calls) == 1


@pytest.mark.usefixtures("current_request_with_host", "mock_impl", "mock_setup_entry")
@pytest.mark.parametrize(
    ("unique_id", "locations_response", "token_response", "reason"),
    [
        pytest.param(
            str(ACCOUNT_ID),
            {"json": OTHER_ACCOUNT_LOCATIONS},
            None,
            "wrong_account",
            id="wrong_account",
        ),
        pytest.param(
            str(ACCOUNT_ID),
            {"json": NO_CURRENT_USER_LOCATIONS},
            None,
            "unknown_account",
            id="unknown_account",
        ),
        pytest.param(
            str(ACCOUNT_ID),
            {"status": HTTPStatus.UNAUTHORIZED, "json": {}},
            None,
            "invalid_auth",
            id="invalid_auth",
        ),
        pytest.param(
            str(ACCOUNT_ID),
            {"exc": ClientConnectionError},
            None,
            "cannot_connect",
            id="cannot_connect",
        ),
        pytest.param(
            str(ACCOUNT_ID), {"json": []}, None, "no_locations", id="no_locations"
        ),
        pytest.param(
            str(ACCOUNT_ID),
            {"json": ACCOUNT_LOCATIONS},
            {"status": HTTPStatus.INTERNAL_SERVER_ERROR, "json": {}},
            "oauth_failed",
            id="oauth_failed",
        ),
        pytest.param(
            DOMAIN,
            {"json": OTHER_ACCOUNT_LOCATIONS},
            None,
            "already_configured",
            id="old_id_and_account_already_added",
        ),
    ],
)
async def test_reauthentication_error_and_recover(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    aioclient_mock: AiohttpClientMocker,
    unique_id: str,
    locations_response: dict[str, Any],
    token_response: dict[str, Any] | None,
    reason: str,
) -> None:
    """Test a failed try to sign in again, and signing in on a second try."""
    entry = create_entry(unique_id, "old-token")
    entry.add_to_hass(hass)
    create_entry(str(OTHER_ACCOUNT_ID), "other-token").add_to_hass(hass)
    # Setting up the first entry also sets up the other one
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await async_sign_in(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        result["flow_id"],
        locations_response,
        "failed-token",
        token_response=token_response,
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert entry.unique_id == unique_id
    assert entry.data["token"]["access_token"] == "old-token"

    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await async_sign_in(
        hass,
        hass_client_no_auth,
        aioclient_mock,
        result["flow_id"],
        {"json": ACCOUNT_LOCATIONS},
        "new-token",
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.unique_id == str(ACCOUNT_ID)
    assert entry.data["token"]["access_token"] == "new-token"
