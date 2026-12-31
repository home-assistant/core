"""Test the ENGIE Belgium config flow."""

from unittest.mock import AsyncMock, MagicMock, patch

from aioengiebelgium import (
    EngieBeAuthenticationError,
    EngieBeCaptchaRequiredError,
    EngieBeCommunicationError,
    EngieBeError,
    EngieBeMfaError,
    MfaMethod,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.components.engie_be.const import (
    CONF_MFA_METHOD,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ACCESS_TOKEN, CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .conftest import EMAIL, PASSWORD, SUBJECT, setup_entry

USER_INPUT = {
    CONF_EMAIL: EMAIL,
    CONF_PASSWORD: PASSWORD,
    CONF_MFA_METHOD: "sms",
}


async def test_full_flow(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test the full user config flow."""
    mock_engie_client.return_value.subject = SUBJECT
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    sentinel_session = MagicMock()
    with patch(
        "homeassistant.components.engie_be.config_flow.async_create_clientsession",
        return_value=sentinel_session,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"

    call_kwargs = (
        mock_engie_client.return_value.async_start_authentication.call_args.kwargs
    )
    assert call_kwargs["auth_session"] is sentinel_session
    assert call_kwargs["auth_session"] is not async_get_clientsession(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == EMAIL
    assert result["data"][CONF_EMAIL] == EMAIL
    assert result["data"]["access_token"] == "new-access-token"
    assert result["data"]["refresh_token"] == "new-refresh-token"
    assert CONF_PASSWORD not in result["data"]
    assert result["result"].unique_id == SUBJECT


@pytest.mark.parametrize(
    ("exception", "error", "logged"),
    [
        (EngieBeCommunicationError("boom"), "cannot_connect", False),
        (EngieBeAuthenticationError("boom"), "invalid_auth", False),
        (EngieBeCaptchaRequiredError("boom"), "captcha_required", False),
        (EngieBeError("boom"), "unknown", True),
    ],
)
async def test_user_step_errors(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_setup_entry: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    exception: Exception,
    error: str,
    logged: bool,
) -> None:
    """Test recoverable errors on the user step."""
    mock_engie_client.return_value.subject = SUBJECT
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )

    mock_engie_client.return_value.async_start_authentication.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    assert ("Unexpected error during authentication" in caplog.text) is logged

    mock_engie_client.return_value.async_start_authentication.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_setup_entry.called


async def test_mfa_wrong_code_can_retry(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_auth_flow: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test a wrong MFA code keeps the flow open for a corrected retry."""
    mock_engie_client.return_value.subject = SUBJECT
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["step_id"] == "mfa"

    mock_auth_flow.async_submit_mfa.side_effect = EngieBeMfaError("bad code")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "000000"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert result["errors"] == {"base": "invalid_mfa_code"}

    mock_auth_flow.async_submit_mfa.side_effect = None
    mock_auth_flow.async_submit_mfa.return_value = ("access", "refresh")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_setup_entry.called


@pytest.mark.parametrize(
    ("exception", "error", "logged"),
    [
        pytest.param(
            EngieBeAuthenticationError("boom"), "invalid_auth", False, id="invalid_auth"
        ),
        pytest.param(
            EngieBeCaptchaRequiredError("boom"),
            "captcha_required",
            False,
            id="captcha_required",
        ),
        pytest.param(
            EngieBeCommunicationError("boom"),
            "cannot_connect",
            False,
            id="cannot_connect",
        ),
        pytest.param(EngieBeError("boom"), "unknown", True, id="unknown"),
    ],
)
async def test_terminal_mfa_failure_returns_to_credentials(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_auth_flow: MagicMock,
    mock_setup_entry: AsyncMock,
    caplog: pytest.LogCaptureFixture,
    exception: Exception,
    error: str,
    logged: bool,
) -> None:
    """Test a terminal MFA failure sends the user back to the credentials step."""
    mock_engie_client.return_value.subject = SUBJECT
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["step_id"] == "mfa"

    mock_auth_flow.async_submit_mfa.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "000000"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    assert ("Unexpected error during MFA submission" in caplog.text) is logged

    mock_auth_flow.async_submit_mfa.side_effect = None
    mock_auth_flow.async_submit_mfa.return_value = ("access", "refresh")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert mock_engie_client.return_value.async_start_authentication.call_count == 2

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_setup_entry.called


async def test_already_configured(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test aborting when the JWT subject is already configured."""
    mock_engie_client.return_value.subject = SUBJECT
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(mock_config_entry, unique_id=SUBJECT)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_two_accounts_get_distinct_entries(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test that two distinct JWT subjects create two distinct entries."""
    other_subject = "auth0|7a3c9e21b48f5d0261af3d77"
    for subject in (SUBJECT, other_subject):
        mock_engie_client.return_value.subject = subject
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )
        assert result["step_id"] == "mfa"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"code": "123456"}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY

    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 2
    assert {entry.unique_id for entry in entries} == {SUBJECT, other_subject}


async def test_jwt_subject_missing_shows_form_error(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_setup_entry: AsyncMock,
) -> None:
    """Test that a missing JWT subject shows a form error on the MFA step."""
    mock_engie_client.return_value.subject = None

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["step_id"] == "mfa"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert result["errors"] == {"base": "invalid_auth"}

    mock_engie_client.return_value.subject = SUBJECT
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert mock_setup_entry.called


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_flow(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reauthentication only replaces the tokens and keeps the title."""
    mock_engie_client.return_value.subject = SUBJECT
    mock_config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        mock_config_entry,
        title="My ENGIE account",
        data={**mock_config_entry.data, CONF_MFA_METHOD: MfaMethod.EMAIL.value},
    )

    result = await mock_config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"][CONF_EMAIL] == EMAIL

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    mock_engie_client.return_value.async_start_authentication.assert_called_once()
    assert mock_engie_client.return_value.async_start_authentication.call_args.args[
        :3
    ] == (EMAIL, "new-password", MfaMethod.EMAIL)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.title == "My ENGIE account"
    assert mock_config_entry.data == {
        CONF_EMAIL: EMAIL,
        CONF_MFA_METHOD: MfaMethod.EMAIL.value,
        CONF_ACCESS_TOKEN: "new-access-token",
        CONF_REFRESH_TOKEN: "new-refresh-token",
    }


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        pytest.param(
            EngieBeCommunicationError("boom"), "cannot_connect", id="cannot_connect"
        ),
        pytest.param(
            EngieBeAuthenticationError("boom"), "invalid_auth", id="invalid_auth"
        ),
        pytest.param(
            EngieBeCaptchaRequiredError("boom"),
            "captcha_required",
            id="captcha_required",
        ),
        pytest.param(EngieBeError("boom"), "unknown", id="unknown"),
    ],
)
@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_flow_errors(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    error: str,
) -> None:
    """Test recoverable errors in the reauthentication flow."""
    mock_engie_client.return_value.subject = SUBJECT
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)

    mock_engie_client.return_value.async_start_authentication.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": error}

    mock_engie_client.return_value.async_start_authentication.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password"}
    )
    assert result["step_id"] == "mfa"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_config_entry.data[CONF_ACCESS_TOKEN] == "new-access-token"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reauth_terminal_mfa_failure_returns_to_password_step(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_auth_flow: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a terminal MFA failure in reauth sends the user back to the password step."""
    mock_engie_client.return_value.subject = SUBJECT
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password"}
    )
    assert result["step_id"] == "mfa"

    mock_auth_flow.async_submit_mfa.side_effect = EngieBeCommunicationError("boom")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "000000"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}

    mock_auth_flow.async_submit_mfa.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert mock_engie_client.return_value.async_start_authentication.call_count == 2

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


async def test_reauth_flow_unique_id_mismatch(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test reauthentication aborts when signing in to a different account."""
    mock_engie_client.return_value.subject = "auth0|7a3c9e21b48f5d0261af3d77"
    mock_config_entry.add_to_hass(hass)

    result = await mock_config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new-password"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_config_entry.data[CONF_ACCESS_TOKEN] == "access-token"


async def test_reconfigure_flow(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that reconfiguration updates the entry and reloads it."""
    mock_engie_client.return_value.subject = SUBJECT
    await setup_entry(hass, mock_config_entry)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_EMAIL: "new-email@example.com",
            CONF_PASSWORD: "new-password",
            CONF_MFA_METHOD: "email",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert mock_engie_client.return_value.async_start_authentication.call_args.args[
        :3
    ] == ("new-email@example.com", "new-password", MfaMethod.EMAIL)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert mock_config_entry.title == "new-email@example.com"
    assert mock_config_entry.data == {
        CONF_EMAIL: "new-email@example.com",
        CONF_MFA_METHOD: "email",
        CONF_ACCESS_TOKEN: "new-access-token",
        CONF_REFRESH_TOKEN: "new-refresh-token",
    }
    assert mock_engie_client.call_args.kwargs[CONF_ACCESS_TOKEN] == "new-access-token"
    assert mock_engie_client.call_args.kwargs[CONF_REFRESH_TOKEN] == "new-refresh-token"
    assert mock_config_entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("exception", "error"),
    [
        pytest.param(
            EngieBeCommunicationError("boom"), "cannot_connect", id="cannot_connect"
        ),
        pytest.param(
            EngieBeAuthenticationError("boom"), "invalid_auth", id="invalid_auth"
        ),
        pytest.param(
            EngieBeCaptchaRequiredError("boom"),
            "captcha_required",
            id="captcha_required",
        ),
        pytest.param(EngieBeError("boom"), "unknown", id="unknown"),
    ],
)
async def test_reconfigure_flow_errors(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_config_entry: MockConfigEntry,
    exception: Exception,
    error: str,
) -> None:
    """Test recoverable errors in the reconfigure flow."""
    mock_engie_client.return_value.subject = SUBJECT
    await setup_entry(hass, mock_config_entry)

    result = await mock_config_entry.start_reconfigure_flow(hass)

    mock_engie_client.return_value.async_start_authentication.side_effect = exception
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_EMAIL: EMAIL,
            CONF_PASSWORD: "new-password",
            CONF_MFA_METHOD: "sms",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}

    mock_engie_client.return_value.async_start_authentication.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_EMAIL: EMAIL,
            CONF_PASSWORD: "new-password",
            CONF_MFA_METHOD: "sms",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()


async def test_reconfigure_terminal_mfa_failure_returns_to_credentials_step(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_auth_flow: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a terminal MFA failure in reconfigure sends the user back to the credentials step."""
    mock_engie_client.return_value.subject = SUBJECT
    await setup_entry(hass, mock_config_entry)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_EMAIL: EMAIL,
            CONF_PASSWORD: "new-password",
            CONF_MFA_METHOD: "sms",
        },
    )
    assert result["step_id"] == "mfa"

    mock_auth_flow.async_submit_mfa.side_effect = EngieBeCommunicationError("boom")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "000000"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "cannot_connect"}

    mock_auth_flow.async_submit_mfa.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_EMAIL: EMAIL,
            CONF_PASSWORD: "new-password",
            CONF_MFA_METHOD: "sms",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert mock_engie_client.return_value.async_start_authentication.call_count == 2

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()


async def test_reconfigure_flow_unique_id_mismatch(
    hass: HomeAssistant,
    mock_engie_client: MagicMock,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test that reconfiguration aborts when signing in to a different account."""
    mock_engie_client.return_value.subject = "auth0|7a3c9e21b48f5d0261af3d77"
    await setup_entry(hass, mock_config_entry)

    result = await mock_config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_EMAIL: EMAIL,
            CONF_PASSWORD: "new-password",
            CONF_MFA_METHOD: "sms",
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert mock_config_entry.title == EMAIL
    assert mock_config_entry.data == {
        CONF_EMAIL: EMAIL,
        CONF_MFA_METHOD: "sms",
        CONF_ACCESS_TOKEN: "access-token",
        CONF_REFRESH_TOKEN: "refresh-token",
    }
