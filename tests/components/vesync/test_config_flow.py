"""Test for vesync config flow."""

from unittest.mock import PropertyMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyvesync.const import TwoFactorAuthMethod
from pyvesync.utils.errors import (
    ResponseInfo,
    TwoFactorChallenge,
    VeSyncLoginError,
    VeSyncServerError,
    VeSyncTwoFactorError,
    VeSyncTwoFactorRequiredError,
)

from homeassistant.components.vesync import DOMAIN
from homeassistant.components.vesync.const import CONF_SESSION
from homeassistant.config_entries import SOURCE_DHCP, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_CODE, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo

SESSION = {
    "token": "TESTTOKEN",
    "account_id": "TESTACCOUNTID",
    "country_code": "US",
    "current_region": "US",
}


async def test_abort_duplicate_unique_id(hass: HomeAssistant, config_entry) -> None:
    """Test if we abort because component is already setup under that Account ID."""
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    with (
        patch("pyvesync.vesync.VeSync.login"),
        patch(
            "pyvesync.vesync.VeSync.account_id", new_callable=PropertyMock
        ) as mock_account_id,
    ):
        mock_account_id.return_value = "TESTACCOUNTID"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user@user.com", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_invalid_login_error(hass: HomeAssistant) -> None:
    """Test if we return error for invalid username and password."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] is FlowResultType.FORM

    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=VeSyncLoginError("Mock login failed"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    with (
        patch("pyvesync.vesync.VeSync.login"),
        patch("homeassistant.components.vesync.async_setup_entry", return_value=None),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_config_flow_user_input(hass: HomeAssistant) -> None:
    """Test config flow with user input."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] is FlowResultType.FORM

    with patch("pyvesync.vesync.VeSync.login"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_USERNAME] == "user"
    assert result["data"][CONF_PASSWORD] == "pass"
    assert result["result"].unique_id == "TESTACCOUNTID"


async def test_reauth_flow(hass: HomeAssistant) -> None:
    """Test a successful reauth flow."""
    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="account_id",
        version=1,
        minor_version=3,
    )
    mock_entry.add_to_hass(hass)

    result = await mock_entry.start_reauth_flow(hass)

    assert result["step_id"] == "reauth_confirm"
    assert result["type"] is FlowResultType.FORM
    with (
        patch("pyvesync.vesync.VeSync") as mock_vesync,
        patch(
            "pyvesync.auth.VeSyncAuth._account_id", new_callable=PropertyMock
        ) as mock_account_id,
    ):
        instance = mock_vesync.return_value
        instance.login.return_value = None
        mock_account_id.return_value = "account_id"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert mock_entry.data == {
        CONF_SESSION: {**SESSION, "account_id": "account_id"},
        CONF_USERNAME: "new-username",
        CONF_PASSWORD: "new-password",
    }


async def test_reauth_flow_invalid_auth(hass: HomeAssistant) -> None:
    """Test an authorization error reauth flow."""

    mock_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="account_id",
        version=1,
        minor_version=3,
    )
    mock_entry.add_to_hass(hass)

    result = await mock_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    assert result["type"] is FlowResultType.FORM

    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=VeSyncLoginError("Mock login failed"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
        )

    assert result["type"] is FlowResultType.FORM
    with (
        patch("pyvesync.vesync.VeSync") as mock_vesync,
        patch(
            "pyvesync.auth.VeSyncAuth._account_id", new_callable=PropertyMock
        ) as mock_account_id,
    ):
        instance = mock_vesync.return_value
        instance.login.return_value = None
        mock_account_id.return_value = "account_id"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


@pytest.mark.parametrize(
    "hostname",
    [
        pytest.param("Levoit-Purifier", id="levoit"),
        pytest.param("Cosori-AirFryer", id="cosori"),
    ],
)
async def test_dhcp_discovery(
    hass: HomeAssistant, device_registry: dr.DeviceRegistry, hostname: str
) -> None:
    """Test DHCP discovery flow."""

    service_info = DhcpServiceInfo(
        hostname=hostname,
        ip="1.2.3.4",
        macaddress="aabbccddeeff",
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=service_info,
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    # Configure the flow to create the config entry
    with patch("pyvesync.vesync.VeSync.login"):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "TESTACCOUNTID"


async def test_dhcp_discovery_duplicate(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test DHCP discovery flow with already setup integration."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_DHCP},
        data=DhcpServiceInfo(
            hostname="Levoit-Purifier",
            ip="1.2.3.4",
            macaddress="aabbccddeeff",
        ),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_flow(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test a successful reconfigure flow."""
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {
        CONF_SESSION: SESSION,
        CONF_USERNAME: "new-username",
        CONF_PASSWORD: "new-password",
    }


@pytest.mark.usefixtures("mock_setup_entry")
async def test_reconfigure_flow_invalid_auth(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test the reconfigure flow recovers from an authentication error."""
    result = await config_entry.start_reconfigure_flow(hass)

    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=VeSyncLoginError("Mock login failed"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "new-username", CONF_PASSWORD: "new-password"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data == {
        CONF_SESSION: SESSION,
        CONF_USERNAME: "new-username",
        CONF_PASSWORD: "new-password",
    }


async def test_reconfigure_flow_wrong_account(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test the reconfigure flow aborts when logging in to another account."""
    result = await config_entry.start_reconfigure_flow(hass)

    with patch(
        "pyvesync.auth.VeSyncAuth._account_id",
        new_callable=PropertyMock,
        return_value="OTHERACCOUNTID",
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "other-username", CONF_PASSWORD: "other-password"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    assert config_entry.data == {CONF_USERNAME: "user", CONF_PASSWORD: "pass"}


async def test_reconfigure_flow_unmigrated_entry(hass: HomeAssistant) -> None:
    """Test reconfiguring an entry still waiting for its account ID."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        minor_version=2,
    )
    entry.add_to_hass(hass)
    # Setup fails to log in, so the entry keeps waiting for its account ID
    with patch(
        "pyvesync.vesync.VeSync.login", side_effect=VeSyncServerError("Mock error")
    ):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "user", CONF_PASSWORD: "new-password"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == "TESTACCOUNTID"
    assert entry.data == {
        CONF_USERNAME: "user",
        CONF_PASSWORD: "new-password",
        CONF_SESSION: SESSION,
    }


async def test_reconfigure_flow_unmigrated_entry_already_configured(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Test reconfiguring an entry without account ID to a configured account."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_USERNAME: "user", CONF_PASSWORD: "old-pass"},
        minor_version=2,
    )
    entry.add_to_hass(hass)
    # Setup fails to log in, so the entry keeps waiting for its account ID
    with patch(
        "pyvesync.vesync.VeSync.login", side_effect=VeSyncServerError("Mock error")
    ):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    result = await entry.start_reconfigure_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert entry.unique_id is None
    assert entry.data == {CONF_USERNAME: "user", CONF_PASSWORD: "old-pass"}


async def test_reconfigure_flow_unmigrated_entry_wrong_account(
    hass: HomeAssistant,
) -> None:
    """Test reconfiguring an entry without account ID to a different username."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_USERNAME: "user", CONF_PASSWORD: "pass"},
        minor_version=2,
    )
    entry.add_to_hass(hass)
    # Setup fails to log in, so the entry keeps waiting for its account ID
    with patch(
        "pyvesync.vesync.VeSync.login", side_effect=VeSyncServerError("Mock error")
    ):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    result = await entry.start_reconfigure_flow(hass)

    with patch("pyvesync.vesync.VeSync.login") as mock_login:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {CONF_USERNAME: "other-username", CONF_PASSWORD: "other-password"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "unique_id_mismatch"
    mock_login.assert_not_called()
    assert entry.unique_id is None
    assert entry.data == {CONF_USERNAME: "user", CONF_PASSWORD: "pass"}


def challenge(
    method: TwoFactorAuthMethod = TwoFactorAuthMethod.OTP,
) -> VeSyncTwoFactorRequiredError:
    """Return a synthetic pending login challenge."""
    return VeSyncTwoFactorRequiredError(
        TwoFactorChallenge(
            biz_token="challenge", methods=(method,), email="user@example.com"
        )
    )


@pytest.mark.usefixtures("mock_setup_entry")
@pytest.mark.parametrize("mode", ["user", "reauth", "reconfigure"])
async def test_authenticator_login(hass: HomeAssistant, mode: str) -> None:
    """Complete verification using the original challenge and retain only the session."""
    if mode == "user":
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    else:
        entry = MockConfigEntry(
            domain=DOMAIN,
            unique_id="TESTACCOUNTID",
            version=1,
            minor_version=3,
            data={CONF_USERNAME: "old", CONF_PASSWORD: "old"},
        )
        entry.add_to_hass(hass)
        result = (
            await entry.start_reauth_flow(hass)
            if mode == "reauth"
            else await entry.start_reconfigure_flow(hass)
        )
    credentials = {CONF_USERNAME: "user", CONF_PASSWORD: "pass"}
    with (
        patch("pyvesync.VeSync.login", side_effect=challenge()) as login,
        patch(
            "pyvesync.VeSync.complete_2fa_login",
            side_effect=[
                VeSyncTwoFactorError(
                    ResponseInfo(
                        name="TFA_VERIFICATION_CODE_NOT_MATCH",
                        error_type="2fa",
                        message="Invalid",
                    )
                ),
                True,
            ],
        ) as verify,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], credentials
        )
        assert result["step_id"] == "mfa"
        for code in ("abc123", "123456"):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_CODE: code}
            )
            assert result["errors"] == {CONF_CODE: "invalid_code"}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_CODE: "012 345"}
        )
        login.assert_awaited_once()
        assert verify.await_count == 2
        verify.assert_awaited_with("012345", method=TwoFactorAuthMethod.OTP)
    if mode == "user":
        assert result["type"] is FlowResultType.CREATE_ENTRY
        entry = result["result"]
    else:
        assert result["reason"] == f"{mode}_successful"
    assert entry.data == {**credentials, CONF_SESSION: SESSION}
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("BIZ_TOKEN_EXPIRED", "challenge_expired"),
        ("ACCOUNT_LOCK", "verification_failed"),
        ("network", "verification_failed"),
        ("email", "unsupported_mfa"),
    ],
)
async def test_authenticator_abort(
    hass: HomeAssistant, failure: str, reason: str
) -> None:
    """Stop expired, locked or unsupported challenges without an entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    method = (
        TwoFactorAuthMethod.EMAIL if failure == "email" else TwoFactorAuthMethod.OTP
    )
    error = (
        VeSyncServerError("offline")
        if failure == "network"
        else VeSyncTwoFactorError(
            ResponseInfo(name=failure, error_type="2fa", message="Rejected")
        )
    )
    with (
        patch("pyvesync.VeSync.login", side_effect=challenge(method)),
        patch("pyvesync.VeSync.complete_2fa_login", side_effect=error),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: "user", CONF_PASSWORD: "pass"}
        )
        if failure != "email":
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_CODE: "123456"}
            )
    assert result["reason"] == reason
    assert not hass.config_entries.async_entries(DOMAIN)


@pytest.mark.parametrize(
    ("mode", "reason"),
    [("reauth", "wrong_account"), ("reconfigure", "unique_id_mismatch")],
)
async def test_authenticator_wrong_account(
    hass: HomeAssistant, config_entry: MockConfigEntry, mode: str, reason: str
) -> None:
    """Reject a different account after verification without replacing the session."""
    original = dict(config_entry.data)
    result = (
        await config_entry.start_reauth_flow(hass)
        if mode == "reauth"
        else await config_entry.start_reconfigure_flow(hass)
    )
    with (
        patch("pyvesync.VeSync.login", side_effect=challenge()),
        patch("pyvesync.VeSync.complete_2fa_login", return_value=True),
        patch(
            "pyvesync.VeSync.account_id",
            new_callable=PropertyMock,
            return_value="other",
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: "other", CONF_PASSWORD: "new"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_CODE: "012345"}
        )
    assert result["reason"] == reason
    assert config_entry.data == original
