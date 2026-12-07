"""Test the Mijn Farmad Apotheek config flow."""

from typing import Any
from unittest.mock import MagicMock

from aiofarmad import (
    FarmadAuthenticationError,
    FarmadCommunicationError,
    FarmadMfaRequiredError,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.mijn_farmad_apotheek.const import (
    CONF_REFRESH_TOKEN,
    DOMAIN,
)
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_CODE, CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from . import (
    API_ACCESS_TOKEN,
    API_ACCOUNT_EMAIL,
    API_ACCOUNT_FULL_NAME,
    API_ACCOUNT_ID,
    API_OTP,
    API_OTP_2,
    ENTRY_DATA,
    USER_INPUT,
    get_mock_account,
)

REAUTH_INPUT = {CONF_PASSWORD: "mock-password"}
RECONFIGURE_INPUT = {
    CONF_EMAIL: API_ACCOUNT_EMAIL,
    CONF_PASSWORD: "mock-password",
}
NEW_ENTRY_DATA = {
    CONF_EMAIL: API_ACCOUNT_EMAIL,
    CONF_ACCESS_TOKEN: "new-access-token",
    CONF_REFRESH_TOKEN: "new-refresh-token",
}

LOGIN_ERRORS = [
    pytest.param(FarmadAuthenticationError("mock"), "invalid_auth", id="invalid_auth"),
    pytest.param(
        FarmadCommunicationError("mock"), "cannot_connect", id="cannot_connect"
    ),
    pytest.param(RuntimeError("mock"), "unknown", id="unknown"),
]

MFA_ERRORS = [
    pytest.param(
        FarmadAuthenticationError("mock"),
        {CONF_CODE: "wrong_code"},
        id="wrong_code",
    ),
    pytest.param(
        FarmadCommunicationError("mock"),
        {"base": "cannot_connect"},
        id="cannot_connect",
    ),
    pytest.param(RuntimeError("mock"), {"base": "unknown"}, id="unknown"),
]

EXISTING_ENTRY_FLOWS = [
    pytest.param(
        "start_reauth_flow",
        REAUTH_INPUT,
        "reauth_confirm",
        "reauth_successful",
        id="reauth",
    ),
    pytest.param(
        "start_reconfigure_flow",
        RECONFIGURE_INPUT,
        "reconfigure",
        "reconfigure_successful",
        id="reconfigure",
    ),
]

EXISTING_ENTRY_STARTS = [
    pytest.param("start_reauth_flow", REAUTH_INPUT, "reauth_confirm", id="reauth"),
    pytest.param(
        "start_reconfigure_flow", RECONFIGURE_INPUT, "reconfigure", id="reconfigure"
    ),
]


@pytest.fixture
def mock_new_tokens(mock_farmad_client: MagicMock) -> None:
    """Make the login return a new token pair."""
    client = mock_farmad_client.return_value
    client.access_token = "new-access-token"
    client.refresh_token = "new-refresh-token"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form(hass: HomeAssistant, mock_farmad_client: MagicMock) -> None:
    """Test a successful flow creates an entry that holds the token pair."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == API_ACCOUNT_FULL_NAME
    assert result["data"] == ENTRY_DATA
    assert result["result"].unique_id == API_ACCOUNT_ID
    client = mock_farmad_client.return_value
    client.async_login.assert_awaited_once()
    client.async_close.assert_awaited_once()
    assert mock_farmad_client.call_args.kwargs["otp_provider"] is None


@pytest.mark.parametrize(("side_effect", "error"), LOGIN_ERRORS)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_errors(
    hass: HomeAssistant,
    mock_farmad_client: MagicMock,
    side_effect: Exception,
    error: str,
) -> None:
    """Test the form shows the login error and recovers on the next attempt."""
    client = mock_farmad_client.return_value
    client.async_login.side_effect = side_effect
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    client.async_login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_no_access_token(
    hass: HomeAssistant, mock_farmad_client: MagicMock
) -> None:
    """Test the form shows invalid_auth without an access token and then recovers."""
    client = mock_farmad_client.return_value
    client.access_token = None
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    client.access_token = API_ACCESS_TOKEN
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_mfa(hass: HomeAssistant, mock_farmad_client: MagicMock) -> None:
    """Test a two-factor account asks for the code and then creates the entry."""
    client = mock_farmad_client.return_value
    client.async_login.side_effect = [FarmadMfaRequiredError("mock"), None]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: API_OTP}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == API_ACCOUNT_FULL_NAME
    assert result["data"] == ENTRY_DATA
    assert result["result"].unique_id == API_ACCOUNT_ID
    provider = mock_farmad_client.call_args.kwargs["otp_provider"]
    assert await provider() == API_OTP


@pytest.mark.parametrize(("side_effect", "errors"), MFA_ERRORS)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_form_mfa_errors(
    hass: HomeAssistant,
    mock_farmad_client: MagicMock,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test the code step shows the error and recovers on the next attempt."""
    client = mock_farmad_client.return_value
    client.async_login.side_effect = [FarmadMfaRequiredError("mock"), side_effect]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: API_OTP}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert result["errors"] == errors

    client.async_login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: API_OTP_2}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("mock_setup_entry", "mock_farmad_client")
async def test_already_configured(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test the flow aborts when an entry is already configured."""
    mock_config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


@pytest.mark.usefixtures("mock_setup_entry", "mock_new_tokens")
async def test_reauth(
    hass: HomeAssistant,
    mock_farmad_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reauthentication asks only the password and renews the token pair."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {}
    assert result["description_placeholders"]["account"] == API_ACCOUNT_EMAIL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], REAUTH_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_farmad_client.call_args.kwargs["email"] == API_ACCOUNT_EMAIL
    assert mock_config_entry.data == NEW_ENTRY_DATA


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_without_refresh_token(
    hass: HomeAssistant,
    mock_farmad_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reauthentication keeps the refresh token when login returns none."""
    mock_config_entry.add_to_hass(hass)
    mock_farmad_client.return_value.refresh_token = None

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], REAUTH_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data == ENTRY_DATA


@pytest.mark.usefixtures("mock_setup_entry", "mock_new_tokens")
async def test_reconfigure(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguration renews the token pair of the existing entry."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], RECONFIGURE_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == NEW_ENTRY_DATA


@pytest.mark.usefixtures("mock_setup_entry", "mock_new_tokens")
async def test_reconfigure_new_email(
    hass: HomeAssistant, mock_config_entry: MockConfigEntry
) -> None:
    """Test reconfiguration updates the email address of the entry."""
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {**RECONFIGURE_INPUT, CONF_EMAIL: "new-address@example.com"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert mock_config_entry.data == {
        **NEW_ENTRY_DATA,
        CONF_EMAIL: "new-address@example.com",
    }


@pytest.mark.parametrize(
    ("start", "user_input", "step_id", "reason"), EXISTING_ENTRY_FLOWS
)
@pytest.mark.usefixtures("mock_setup_entry", "mock_new_tokens")
async def test_existing_entry_mfa(
    hass: HomeAssistant,
    mock_farmad_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    start: str,
    user_input: dict[str, Any],
    step_id: str,
    reason: str,
) -> None:
    """Test reauthentication and reconfiguration of a two-factor account."""
    mock_config_entry.add_to_hass(hass)
    client = mock_farmad_client.return_value
    client.async_login.side_effect = [FarmadMfaRequiredError("mock"), None]

    result = await getattr(mock_config_entry, start)(hass)
    assert result["step_id"] == step_id
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: API_OTP}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert mock_farmad_client.call_args.kwargs["email"] == API_ACCOUNT_EMAIL
    assert mock_config_entry.data == NEW_ENTRY_DATA


@pytest.mark.parametrize(("side_effect", "errors"), MFA_ERRORS)
@pytest.mark.parametrize(
    ("start", "user_input", "step_id", "reason"), EXISTING_ENTRY_FLOWS
)
@pytest.mark.usefixtures("mock_setup_entry", "mock_new_tokens")
async def test_existing_entry_mfa_errors(
    hass: HomeAssistant,
    mock_farmad_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    start: str,
    user_input: dict[str, Any],
    step_id: str,
    reason: str,
    side_effect: Exception,
    errors: dict[str, str],
) -> None:
    """Test the code step of a reauthentication or reconfiguration recovers."""
    mock_config_entry.add_to_hass(hass)
    client = mock_farmad_client.return_value
    client.async_login.side_effect = [FarmadMfaRequiredError("mock"), side_effect]

    result = await getattr(mock_config_entry, start)(hass)
    assert result["step_id"] == step_id
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: API_OTP}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert result["errors"] == errors

    client.async_login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: API_OTP_2}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason
    assert mock_config_entry.data == NEW_ENTRY_DATA


@pytest.mark.parametrize(("side_effect", "error"), LOGIN_ERRORS)
@pytest.mark.parametrize(
    ("start", "user_input", "step_id", "reason"), EXISTING_ENTRY_FLOWS
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_existing_entry_errors(
    hass: HomeAssistant,
    mock_farmad_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    start: str,
    user_input: dict[str, Any],
    step_id: str,
    reason: str,
    side_effect: Exception,
    error: str,
) -> None:
    """Test reauthentication and reconfiguration show the error and recover."""
    mock_config_entry.add_to_hass(hass)
    client = mock_farmad_client.return_value
    client.async_login.side_effect = side_effect

    result = await getattr(mock_config_entry, start)(hass)
    assert result["step_id"] == step_id
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["errors"] == {"base": error}

    client.async_login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


@pytest.mark.parametrize(("start", "user_input", "step_id"), EXISTING_ENTRY_STARTS)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_existing_entry_wrong_account(
    hass: HomeAssistant,
    mock_farmad_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    start: str,
    user_input: dict[str, Any],
    step_id: str,
) -> None:
    """Test reauthentication and reconfiguration abort for another account."""
    mock_config_entry.add_to_hass(hass)
    mock_farmad_client.return_value.async_get_account.return_value = get_mock_account(
        account_id="auth0|other-account"
    )

    result = await getattr(mock_config_entry, start)(hass)
    assert result["step_id"] == step_id
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert mock_config_entry.data == ENTRY_DATA
