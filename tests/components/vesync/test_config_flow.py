"""Test for vesync config flow."""

from unittest.mock import PropertyMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pyvesync.mfa import MFAInvalidCodeError
from pyvesync.utils.errors import (
    VeSyncLoginError,
    VeSyncMFARequiredError,
    VeSyncServerError,
)

from homeassistant.components.vesync import DOMAIN
from homeassistant.config_entries import SOURCE_DHCP, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo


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
    assert entry.data == {CONF_USERNAME: "user", CONF_PASSWORD: "new-password"}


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


async def test_mfa_setup_and_invalid_code(hass: HomeAssistant) -> None:
    """An MFA account can retry a code and stores the resulting session."""
    flow = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=VeSyncMFARequiredError("Authenticator code required"),
    ):
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_USERNAME: "user", CONF_PASSWORD: "example"}
        )
    assert flow["step_id"] == "mfa"

    flow = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"otp_code": "123456", "country_code": "HUN"}
    )
    assert flow["errors"] == {"country_code": "invalid_country"}

    with patch(
        "pyvesync.vesync.VeSync.login_with_otp",
        side_effect=MFAInvalidCodeError("invalid code"),
    ):
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"otp_code": "123456", "country_code": "HU"}
        )
    assert flow["errors"] == {"otp_code": "invalid_otp"}

    credentials = {
        "token": "sample-session",
        "account_id": "TESTACCOUNTID",
        "country_code": "HU",
        "current_region": "EU",
    }
    with (
        patch("pyvesync.vesync.VeSync.login_with_otp") as login_otp,
        patch(
            "pyvesync.vesync.VeSync.output_credentials_dict", return_value=credentials
        ),
        patch("homeassistant.components.vesync.async_setup_entry", return_value=None),
    ):
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"otp_code": "123456", "country_code": "HU"}
        )
    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert flow["data"]["session_token"] == "sample-session"
    assert "otp_code" not in flow["data"]
    login_otp.assert_awaited_once_with("123456")


@pytest.mark.parametrize("mode", ["reauth", "reconfigure"])
async def test_mfa_updates_existing_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, mode: str
) -> None:
    """Reauthentication and reconfiguration retain the existing entry."""
    if mode == "reauth":
        flow = await config_entry.start_reauth_flow(hass)
    else:
        flow = await config_entry.start_reconfigure_flow(hass)
    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=VeSyncMFARequiredError("Authenticator code required"),
    ):
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_USERNAME: "user", CONF_PASSWORD: "example"}
        )
    assert flow["step_id"] == "mfa"
    credentials = {
        "token": "sample-session",
        "account_id": "TESTACCOUNTID",
        "country_code": "HU",
        "current_region": "EU",
    }
    with (
        patch("pyvesync.vesync.VeSync.login_with_otp"),
        patch(
            "pyvesync.vesync.VeSync.output_credentials_dict", return_value=credentials
        ),
        patch("homeassistant.components.vesync.async_setup_entry", return_value=None),
    ):
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"otp_code": "123456", "country_code": "HU"}
        )
        await hass.async_block_till_done()
    assert flow["type"] is FlowResultType.ABORT
    assert flow["reason"] == f"{mode}_successful"
    assert config_entry.unique_id == "TESTACCOUNTID"
    assert config_entry.data["session_token"] == "sample-session"
    assert "otp_code" not in config_entry.data


async def test_mfa_reauth_rejects_another_account(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """Do not replace an existing entry with a different VeSync account."""
    flow = await config_entry.start_reauth_flow(hass)
    with patch(
        "pyvesync.vesync.VeSync.login",
        side_effect=VeSyncMFARequiredError("Authenticator code required"),
    ):
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_USERNAME: "user", CONF_PASSWORD: "example"}
        )
    with (
        patch("pyvesync.vesync.VeSync.login_with_otp"),
        patch(
            "pyvesync.vesync.VeSync.account_id", new_callable=PropertyMock
        ) as account,
        patch(
            "pyvesync.vesync.VeSync.output_credentials_dict",
            return_value={
                "token": "sample-session",
                "account_id": "different",
                "country_code": "HU",
                "current_region": "EU",
            },
        ),
    ):
        account.return_value = "different"
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"otp_code": "123456", "country_code": "HU"}
        )
    assert flow["type"] is FlowResultType.ABORT
    assert flow["reason"] == "wrong_account"
    assert "session_token" not in config_entry.data
