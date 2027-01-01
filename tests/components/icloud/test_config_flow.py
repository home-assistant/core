"""Tests for the iCloud config flow."""

from collections.abc import Callable
from contextlib import contextmanager
from threading import Event
from unittest.mock import MagicMock, Mock, PropertyMock, patch

from pyicloud.const import AppleAuthError
from pyicloud.exceptions import (
    PyiCloud2FARequiredException,
    PyiCloudAcceptTermsException,
    PyiCloudAccountLockedException,
    PyiCloudAPIResponseException,
    PyiCloudAuthRequiredException,
    PyiCloudConnectionException,
    PyiCloudFailedLoginException,
    PyiCloudSecurityKeyException,
    PyiCloudSecurityKeyTimeoutException,
    PyiCloudServiceUnavailable,
    PyiCloudTrustedDeviceVerificationException,
)
import pytest
from pytest_homeassistant.common import MockConfigEntry
from requests import HTTPError, Response

from homeassistant.components.icloud import config_flow as config_flow_module
from homeassistant.components.icloud.config_flow import (
    CONF_CODE_FROM_APPLE_DEVICE,
    CONF_REQUEST_NEW_CODE,
    CONF_SECURITY_KEY,
    CONF_TRUSTED_DEVICE,
    CONF_VERIFICATION_CODE,
)
from homeassistant.components.icloud.const import (
    CONF_GPS_ACCURACY_THRESHOLD,
    CONF_INCLUDE_COMPLETED,
    CONF_MAX_INTERVAL,
    CONF_WITH_FAMILY,
    DEFAULT_GPS_ACCURACY_THRESHOLD,
    DEFAULT_INCLUDE_COMPLETED,
    DEFAULT_MAX_INTERVAL,
    DEFAULT_WITH_FAMILY,
    DOMAIN,
)
from homeassistant.config_entries import SOURCE_USER, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .const import (
    MOCK_CONFIG,
    PASSWORD,
    PASSWORD_2,
    TRUSTED_DEVICES,
    USERNAME,
    WITH_FAMILY,
)


@pytest.fixture(name="icloud_bypass_setup", autouse=True)
def icloud_bypass_setup_fixture():
    """Mock component setup."""
    with patch("homeassistant.components.icloud.async_setup_entry", return_value=None):
        yield


@pytest.fixture(name="service")
def mock_controller_service():
    """Mock a successful service."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService"
    ) as service_mock:
        service_mock.return_value.requires_2fa = False
        service_mock.return_value.requires_2sa = True
        service_mock.return_value.trusted_devices = TRUSTED_DEVICES
        service_mock.return_value.send_verification_code = Mock(return_value=True)
        service_mock.return_value.validate_verification_code = Mock(return_value=True)
        yield service_mock


@pytest.fixture(name="service_2fa")
def mock_controller_2fa_service():
    """Mock a successful 2fa service."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService"
    ) as service_mock:
        service_mock.return_value.requires_2fa = True
        service_mock.return_value.requires_2sa = True
        service_mock.return_value.validate_2fa_code = Mock(return_value=True)
        service_mock.return_value.is_trusted_session = False
        yield service_mock


@pytest.fixture(name="service_2fa_failed_request")
def mock_controller_2fa_failed_request_service():
    """Mock a request failure 2fa service."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService"
    ) as service_mock:
        service_mock.return_value.requires_2fa = True
        service_mock.return_value.requires_2sa = True
        service_mock.return_value.is_trusted_session = False
        yield service_mock


@pytest.fixture(name="service_authenticated")
def mock_controller_service_authenticated():
    """Mock a successful service while already authenticate."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService"
    ) as service_mock:
        service_mock.return_value.requires_2fa = False
        service_mock.return_value.requires_2sa = False
        service_mock.return_value.is_trusted_session = True
        service_mock.return_value.trusted_devices = TRUSTED_DEVICES
        service_mock.return_value.send_verification_code = Mock(return_value=True)
        service_mock.return_value.validate_2fa_code = Mock(return_value=True)
        service_mock.return_value.validate_verification_code = Mock(return_value=True)
        yield service_mock


@pytest.fixture(name="service_password_update")
def mock_controller_service_password_authenticated(service_authenticated: MagicMock):
    """Mock a service that needs a password update."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        return_value=service_authenticated(),
    ) as service_mock:
        yield service_mock


@pytest.fixture(name="service_password_update_failed")
def mock_controller_service_password_failed():
    """Mock a service that needs a password update but fails."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=[
            PyiCloudFailedLoginException(msg="Password updated"),
            PyiCloudFailedLoginException(msg="Password updated"),
        ],
    ) as service_mock:
        yield service_mock


@pytest.fixture(name="service_authenticated_no_device")
def mock_controller_service_authenticated_no_device():
    """Mock a successful service while already authenticate, but without device."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService"
    ) as service_mock:
        service_mock.return_value.requires_2fa = False
        service_mock.return_value.requires_2sa = False
        # Pinned: a bare mock attribute is never "unknown", so the challenge
        # test would pass whatever the delivery-route check did.
        service_mock.return_value.two_factor_delivery_method = "trusted_device"
        service_mock.return_value.trusted_devices = TRUSTED_DEVICES
        service_mock.return_value.send_verification_code = Mock(return_value=True)
        service_mock.return_value.validate_verification_code = Mock(return_value=True)
        service_mock.return_value.devices = {}
        yield service_mock


@pytest.fixture(name="service_authenticated_not_trusted")
def mock_controller_service_authenticated_not_trusted():
    """Mock a successful service already authenticated but not trusted."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService"
    ) as service_mock:
        service_mock.return_value.requires_2fa = False
        service_mock.return_value.requires_2sa = False
        service_mock.return_value.is_trusted_session = False
        service_mock.return_value.trusted_devices = TRUSTED_DEVICES
        service_mock.return_value.send_verification_code = Mock(return_value=True)
        service_mock.return_value.validate_2fa_code = Mock(return_value=True)
        service_mock.return_value.validate_verification_code = Mock(return_value=True)
        yield service_mock


@pytest.fixture(name="service_send_verification_code_failed")
def mock_controller_service_send_verification_code_failed():
    """Mock a failed service during sending verification code step."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService"
    ) as service_mock:
        service_mock.return_value.requires_2fa = False
        service_mock.return_value.requires_2sa = True
        service_mock.return_value.trusted_devices = TRUSTED_DEVICES
        service_mock.return_value.send_verification_code = Mock(return_value=False)
        yield service_mock


@pytest.fixture(name="service_validate_2fa_code_failed")
def mock_controller_service_validate_2fa_code_failed():
    """Mock a failed service during validation of 2FA verification code step."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService"
    ) as service_mock:
        service_mock.return_value.requires_2fa = True
        service_mock.return_value.validate_2fa_code = Mock(return_value=False)
        yield service_mock


@pytest.fixture(name="service_validate_verification_code_failed")
def mock_controller_service_validate_verification_code_failed():
    """Mock a failed service during validation of verification code step."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService"
    ) as service_mock:
        service_mock.return_value.requires_2fa = False
        service_mock.return_value.requires_2sa = True
        service_mock.return_value.trusted_devices = TRUSTED_DEVICES
        service_mock.return_value.send_verification_code = Mock(return_value=True)
        service_mock.return_value.validate_verification_code = Mock(return_value=False)
        yield service_mock


def _accept_2fa_code(service: MagicMock) -> None:
    """Accept the next 2FA code, which makes the session trusted."""

    def _validate_2fa_code(code: str) -> bool:
        service.requires_2fa = False
        service.requires_2sa = False
        return True

    service.validate_2fa_code = Mock(side_effect=_validate_2fa_code)


@pytest.mark.usefixtures("service")
async def test_user(hass: HomeAssistant) -> None:
    """Test user config."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    # test with required
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_TRUSTED_DEVICE


@pytest.mark.usefixtures("service_authenticated")
async def test_user_with_cookie(hass: HomeAssistant) -> None:
    """Test user config with presence of a cookie."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    # test with all provided
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_USERNAME: USERNAME,
            CONF_PASSWORD: PASSWORD,
            CONF_WITH_FAMILY: WITH_FAMILY,
            CONF_INCLUDE_COMPLETED: True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    assert result["title"] == USERNAME
    assert result["data"][CONF_USERNAME] == USERNAME
    assert result["data"][CONF_PASSWORD] == PASSWORD
    assert result["data"][CONF_WITH_FAMILY] == WITH_FAMILY
    assert result["data"][CONF_MAX_INTERVAL] == DEFAULT_MAX_INTERVAL
    assert result["data"][CONF_GPS_ACCURACY_THRESHOLD] == DEFAULT_GPS_ACCURACY_THRESHOLD
    assert result["data"][CONF_INCLUDE_COMPLETED] is True


async def test_options_flow(hass: HomeAssistant) -> None:
    """Test that the include_completed option can be toggled."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    with patch("homeassistant.components.icloud.async_setup_entry", return_value=None):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input={CONF_INCLUDE_COMPLETED: True}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_INCLUDE_COMPLETED] is True
    assert config_entry.options[CONF_INCLUDE_COMPLETED] is True


@pytest.mark.usefixtures("service_authenticated")
async def test_user_defaults(hass: HomeAssistant) -> None:
    """Test that the defaults are stored when the user does not override them."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    assert result["data"][CONF_INCLUDE_COMPLETED] == DEFAULT_INCLUDE_COMPLETED


@pytest.mark.usefixtures("service_authenticated")
async def test_login_failed(hass: HomeAssistant) -> None:
    """Test when we have errors during login."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=PyiCloudFailedLoginException(msg="Invalid login"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {CONF_PASSWORD: "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "apple_error_code",
    [-20209, "20209"],
    ids=["numeric", "string"],
)
@pytest.mark.usefixtures("service_authenticated")
async def test_account_locked_during_login(
    hass: HomeAssistant, apple_error_code: int | str
) -> None:
    """Test that a locked Apple Account gets its own error rather than invalid auth."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=PyiCloudAccountLockedException(
            apple_error_code, Mock(spec=Response)
        ),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {CONF_PASSWORD: "account_locked"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME


@pytest.mark.usefixtures("service_authenticated")
async def test_connection_error(hass: HomeAssistant) -> None:
    """Test when iCloud is unreachable during login."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=PyiCloudConnectionException(reason="Connection error"),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {"base": "cannot_connect"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_accept_terms_during_login(hass: HomeAssistant) -> None:
    """Test that a login blocked by updated terms asks the user to accept."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=[
            PyiCloudAcceptTermsException("Terms not accepted"),
            MagicMock(requires_2fa=False, requires_2sa=False),
        ],
    ) as service_mock:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_USER},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "accept_terms"
        assert result["errors"] == {}
        assert service_mock.call_args.kwargs["accept_terms"] is False

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert service_mock.call_args.kwargs["accept_terms"] is True


async def test_accept_terms_failure_is_reported(hass: HomeAssistant) -> None:
    """Test that a terms acceptance which does not stick is reported."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=PyiCloudAcceptTermsException("Terms not accepted"),
    ) as service_mock:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_USER},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "accept_terms"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "accept_terms"
        assert result["errors"] == {"base": "accept_terms_failed"}

        # Accepting a second time gets past Apple and the flow completes.
        service_mock.side_effect = None
        service_mock.return_value = MagicMock(requires_2fa=False, requires_2sa=False)

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_disables_pyicloud_monitor(
    hass: HomeAssistant, service_authenticated: MagicMock
) -> None:
    """Test the config flow disables pyicloud's own Find My monitor."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    assert service_authenticated.call_args.kwargs["refresh_interval"] is None


@pytest.mark.usefixtures("service_authenticated_no_device")
async def test_no_device(hass: HomeAssistant) -> None:
    """Test when we have no devices."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_device"


@contextmanager
def _service_rejecting_the_device_fetch(
    error: Exception, delivery: str = "trusted_device"
):
    """Mock a service that authenticates but is turned down reading devices."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService"
    ) as service_mock:
        service_mock.return_value.requires_2fa = False
        service_mock.return_value.requires_2sa = False
        service_mock.return_value.trusted_devices = TRUSTED_DEVICES
        service_mock.return_value.send_verification_code = Mock(return_value=True)
        service_mock.return_value.validate_verification_code = Mock(return_value=True)
        # Pinned: a bare mock attribute is never "unknown", so the challenge
        # test would pass whatever the delivery-route check did.
        service_mock.return_value.two_factor_delivery_method = delivery
        type(service_mock.return_value).devices = PropertyMock(side_effect=error)
        yield service_mock


async def _submit_user_form(hass: HomeAssistant) -> ConfigFlowResult:
    """Start the user flow and submit the login form, as a user does."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )


def _recover_device_fetch(service_mock: MagicMock) -> None:
    """Let the device fetch succeed, as it does once iCloud answers again."""
    type(service_mock.return_value).devices = PropertyMock(return_value=[MagicMock()])


async def test_device_fetch_challenged_asks_for_a_code(hass: HomeAssistant) -> None:
    """Test that a challenge while reading the devices asks for the code.

    iCloud turns down a session when it is refreshed to read the devices
    rather than while logging in, so the challenge arrives after the login
    the flow already treated as successful.
    """
    with _service_rejecting_the_device_fetch(
        PyiCloud2FARequiredException(USERNAME, Mock(spec=Response))
    ):
        result = await _submit_user_form(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "verification_code"


@pytest.mark.parametrize(
    ("error", "errors"),
    [
        pytest.param(
            PyiCloudAPIResponseException(
                "Authentication required for Account.",
                AppleAuthError.LOGIN_TOKEN_EXPIRED,
            ),
            {"base": "unknown"},
            id="expired",
        ),
        pytest.param(
            PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
            {CONF_PASSWORD: "account_locked"},
            id="explicit_lock",
        ),
    ],
)
async def test_device_fetch_rejected_returns_to_the_form(
    hass: HomeAssistant, error: Exception, errors: dict[str, str]
) -> None:
    """Report a rejection reading devices and allow a manual retry."""
    with _service_rejecting_the_device_fetch(error) as service_mock:
        result = await _submit_user_form(hass)
        service_mock.assert_called_once()
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == errors

        _recover_device_fetch(service_mock)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("service")
async def test_trusted_device(hass: HomeAssistant) -> None:
    """Test trusted_device step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_TRUSTED_DEVICE
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_TRUSTED_DEVICE


@pytest.mark.usefixtures("service")
async def test_trusted_device_success(hass: HomeAssistant) -> None:
    """Test trusted_device step success."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_TRUSTED_DEVICE
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_TRUSTED_DEVICE: 0}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE


async def test_send_verification_code_failed(
    hass: HomeAssistant, service_send_verification_code_failed: MagicMock
) -> None:
    """Test when we have errors during send_verification_code."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_TRUSTED_DEVICE
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_TRUSTED_DEVICE: 0}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_TRUSTED_DEVICE
    assert result["errors"] == {CONF_TRUSTED_DEVICE: "send_verification_code"}

    service = service_send_verification_code_failed.return_value
    service.send_verification_code.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_TRUSTED_DEVICE: 0}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE

    service.requires_2sa = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.usefixtures("service")
async def test_verification_code(hass: HomeAssistant) -> None:
    """Test verification_code step."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_TRUSTED_DEVICE
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_TRUSTED_DEVICE: 0}
    )

    result = await hass.config_entries.flow.async_configure(result["flow_id"])
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE


async def test_verification_code_success(
    hass: HomeAssistant, service: MagicMock
) -> None:
    """Test verification_code step success."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_TRUSTED_DEVICE
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_TRUSTED_DEVICE: 0}
    )
    service.return_value.requires_2sa = False

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    assert result["title"] == USERNAME
    assert result["data"][CONF_USERNAME] == USERNAME
    assert result["data"][CONF_PASSWORD] == PASSWORD
    assert result["data"][CONF_WITH_FAMILY] == DEFAULT_WITH_FAMILY
    assert result["data"][CONF_MAX_INTERVAL] == DEFAULT_MAX_INTERVAL
    assert result["data"][CONF_GPS_ACCURACY_THRESHOLD] == DEFAULT_GPS_ACCURACY_THRESHOLD


async def test_validate_verification_code_failed(
    hass: HomeAssistant, service_validate_verification_code_failed: MagicMock
) -> None:
    """Test when we have errors during validate_verification_code."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_TRUSTED_DEVICE
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_TRUSTED_DEVICE: 0}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_TRUSTED_DEVICE
    assert result["errors"] == {"base": "validate_verification_code"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_TRUSTED_DEVICE: 0}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE

    service = service_validate_verification_code_failed.return_value
    service.validate_verification_code.return_value = True
    service.requires_2sa = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_2fa_code_success(hass: HomeAssistant, service_2fa: MagicMock) -> None:
    """Test 2fa step success."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {}

    service_2fa.return_value.requires_2fa = False
    service_2fa.return_value.requires_2sa = False

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    assert result["title"] == USERNAME
    assert result["data"][CONF_USERNAME] == USERNAME
    assert result["data"][CONF_PASSWORD] == PASSWORD
    assert result["data"][CONF_WITH_FAMILY] == DEFAULT_WITH_FAMILY
    assert result["data"][CONF_MAX_INTERVAL] == DEFAULT_MAX_INTERVAL
    assert result["data"][CONF_GPS_ACCURACY_THRESHOLD] == DEFAULT_GPS_ACCURACY_THRESHOLD


@pytest.mark.parametrize(
    ("code_from_apple_device", "expected_device_calls"),
    [
        pytest.param(True, 1, id="apple-device-code-after-sms-delivery"),
        pytest.param(False, 0, id="sms-code"),
    ],
)
async def test_2fa_code_source(
    hass: HomeAssistant,
    service_2fa: MagicMock,
    code_from_apple_device: bool,
    expected_device_calls: int,
) -> None:
    """Route device codes correctly even when the library selected SMS delivery."""
    service = service_2fa.return_value
    service.two_factor_delivery_method = "sms"
    result = await _submit_user_form(hass)
    assert result["step_id"] == CONF_VERIFICATION_CODE

    _accept_2fa_code(service)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_VERIFICATION_CODE: "123456",
            CONF_CODE_FROM_APPLE_DEVICE: code_from_apple_device,
        },
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    assert service.use_existing_trusted_device_code.call_count == expected_device_calls
    service.validate_2fa_code.assert_called_once_with("123456")
    service.request_2fa_code.assert_not_called()


async def test_2fa_sms_source_survives_failed_code(
    hass: HomeAssistant, service_validate_2fa_code_failed: MagicMock
) -> None:
    """Keep the selected SMS route when redisplaying a rejected code."""
    service = service_validate_2fa_code_failed.return_value
    service.two_factor_delivery_method = "sms"
    result = await _submit_user_form(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_VERIFICATION_CODE: "123456",
            CONF_CODE_FROM_APPLE_DEVICE: False,
        },
    )
    assert result["errors"] == {"base": "validate_verification_code"}

    _accept_2fa_code(service)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "654321"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    service.use_existing_trusted_device_code.assert_not_called()
    service.validate_2fa_code.assert_called_once_with("654321")


async def test_2fa_sms_code_requires_sms_delivery(
    hass: HomeAssistant, service_2fa: MagicMock
) -> None:
    """Do not send an SMS code through the trusted-device verifier."""
    service = service_2fa.return_value
    service.two_factor_delivery_method = "trusted_device"
    result = await _submit_user_form(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_VERIFICATION_CODE: "123456",
            CONF_CODE_FROM_APPLE_DEVICE: False,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "sms_code_not_requested"}
    service.validate_2fa_code.assert_not_called()
    service.request_2fa_code.assert_not_called()

    _accept_2fa_code(service)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={
            CONF_VERIFICATION_CODE: "654321",
            CONF_CODE_FROM_APPLE_DEVICE: True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    service.use_existing_trusted_device_code.assert_called_once()
    service.validate_2fa_code.assert_called_once_with("654321")


async def test_2fa_new_code_success(
    hass: HomeAssistant, service_2fa: MagicMock
) -> None:
    """Test 2fa step success."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {}

    service_2fa.return_value.requires_2fa = False
    service_2fa.return_value.requires_2sa = False

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_REQUEST_NEW_CODE: True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {}


async def test_validate_2fa_code_failed(
    hass: HomeAssistant, service_validate_2fa_code_failed: MagicMock
) -> None:
    """Test when we have errors during validate_verification_code."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {"base": "validate_verification_code"}

    _accept_2fa_code(service_validate_2fa_code_failed.return_value)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_validate_2fa_code_not_provided(
    hass: HomeAssistant, service_2fa: MagicMock
) -> None:
    """Test when we have errors during validate_verification_code if the user didn't provide a code."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: ""}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {"base": "validate_verification_code"}

    _accept_2fa_code(service_2fa.return_value)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_2fa_code_failed_request(
    hass: HomeAssistant, service_2fa_failed_request: MagicMock
) -> None:
    """Test 2fa step failed request."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {}

    service_2fa_failed_request.return_value.request_2fa_code.side_effect = (
        PyiCloudAPIResponseException(reason="PyiCloud error")
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_REQUEST_NEW_CODE: True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {"base": "send_verification_code"}

    service_2fa_failed_request.return_value.request_2fa_code.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_REQUEST_NEW_CODE: True}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    _accept_2fa_code(service_2fa_failed_request.return_value)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_2fa_code_non_pyicloud_error(
    hass: HomeAssistant, service_2fa_failed_request: MagicMock
) -> None:
    """Test 2fa step failed request (non-PyiCloud error)."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {}

    service_2fa_failed_request.return_value.request_2fa_code.side_effect = Exception(
        "Non-PyiCloud error"
    )

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_REQUEST_NEW_CODE: True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {"base": "send_verification_code"}

    service_2fa_failed_request.return_value.request_2fa_code.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_REQUEST_NEW_CODE: True}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    _accept_2fa_code(service_2fa_failed_request.return_value)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_2fa_code_returned_false(
    hass: HomeAssistant, service_2fa_failed_request: MagicMock
) -> None:
    """Test 2fa step failed API response (returned False)."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_USER},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {}

    service_2fa_failed_request.return_value.request_2fa_code.return_value = False

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_REQUEST_NEW_CODE: True}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_VERIFICATION_CODE
    assert result["errors"] == {"base": "send_verification_code"}

    service_2fa_failed_request.return_value.request_2fa_code.return_value = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_REQUEST_NEW_CODE: True}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {}

    _accept_2fa_code(service_2fa_failed_request.return_value)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_accept_terms_during_verification(hass: HomeAssistant) -> None:
    """Test that terms demanded while entering a code can be accepted."""
    challenged = MagicMock(requires_2fa=True, requires_2sa=True)
    challenged.validate_2fa_code = Mock(
        side_effect=PyiCloudAcceptTermsException("Terms not accepted")
    )

    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=[challenged, MagicMock(requires_2fa=False, requires_2sa=False)],
    ) as service_mock:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_USER},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == CONF_VERIFICATION_CODE

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "accept_terms"
        assert result["errors"] == {}

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert service_mock.call_args.kwargs["accept_terms"] is True


async def test_terms_demanded_while_entering_a_flagged_code(
    hass: HomeAssistant,
) -> None:
    """Test that accepting terms does not send a clean login back to code entry.

    The challenge belongs to the session the terms demand discards. Leaving the
    flag set would route the login that follows it to the code form again,
    although nothing is asking for a code any more.
    """
    challenged = MagicMock(requires_2fa=False, requires_2sa=False)
    challenged.two_factor_delivery_method = "sms"
    type(challenged).devices = PropertyMock(
        side_effect=PyiCloud2FARequiredException(USERNAME, Mock(spec=Response))
    )
    challenged.validate_2fa_code = Mock(
        side_effect=PyiCloudAcceptTermsException("Terms not accepted")
    )
    clean = MagicMock(requires_2fa=False, requires_2sa=False)
    clean.devices = [MagicMock()]

    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=[challenged, clean],
    ):
        result = await _submit_user_form(hass)
        assert result["step_id"] == CONF_VERIFICATION_CODE

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_VERIFICATION_CODE: "0"}
        )
        assert result["step_id"] == "accept_terms"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_terms_demanded_when_logging_in_again_without_the_session(
    hass: HomeAssistant,
) -> None:
    """Test that the login without the stored session can ask for the terms."""
    refused = MagicMock()
    refused.authenticate.side_effect = PyiCloudAcceptTermsException("Terms")
    accepted = MagicMock(requires_2fa=False, requires_2sa=False)
    accepted.devices = [MagicMock()]

    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=[
            PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response)),
            refused,
            accepted,
        ],
    ):
        result = await _submit_user_form(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "accept_terms"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_consent_to_the_terms_is_kept_when_logging_in_again(
    hass: HomeAssistant,
) -> None:
    """Test that the login without the stored session carries the given consent.

    The terms are accepted, and the login that follows is then turned down for
    its stored session. The login that replaces it must not ask again.
    """
    retry_service = MagicMock(requires_2fa=False, requires_2sa=False)
    retry_service.devices = [MagicMock()]

    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=[
            PyiCloudAcceptTermsException("Terms"),
            PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response)),
            retry_service,
        ],
    ) as service_mock:
        result = await _submit_user_form(hass)
        assert result["step_id"] == "accept_terms"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert service_mock.call_args_list[2].kwargs["accept_terms"] is True


@pytest.mark.usefixtures("service_password_update")
async def test_password_update(hass: HomeAssistant) -> None:
    """Test that password reauthentication works successfully."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)
    config_entry.runtime_data = MagicMock(api=None)

    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_PASSWORD: PASSWORD_2}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_PASSWORD] == PASSWORD_2


async def test_reauth_device_failure_after_verification(
    hass: HomeAssistant, service_2fa: MagicMock
) -> None:
    """A failed device read after verification must stay in reauthentication."""
    entry = MockConfigEntry(domain=DOMAIN, data=MOCK_CONFIG, unique_id=USERNAME)
    entry.add_to_hass(hass)
    entry.runtime_data = MagicMock(api=None)
    service = service_2fa.return_value
    service.two_factor_delivery_method = "trusted_device"
    _accept_2fa_code(service)
    type(service).devices = PropertyMock(
        side_effect=[PyiCloudServiceUnavailable("offline"), [MagicMock()]]
    )

    flow = await entry.start_reauth_flow(hass)
    flow_id = flow["flow_id"]
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PASSWORD: PASSWORD_2}
    )
    assert result["step_id"] == "verification_code"
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_VERIFICATION_CODE: "123456"}
    )
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}
    assert result["data_schema"]({}) == {CONF_PASSWORD: ""}
    assert entry.data == MOCK_CONFIG

    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_PASSWORD: PASSWORD_2}
    )
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == PASSWORD_2
    service_2fa.assert_called_once()
    service.validate_2fa_code.assert_called_once_with("123456")


async def test_password_update_wrong_password(
    hass: HomeAssistant, service_password_update_failed: MagicMock
) -> None:
    """Test password reauthentication with wrong password returns error."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data=MOCK_CONFIG,
        entry_id="test",
        unique_id=USERNAME,
    )
    config_entry.add_to_hass(hass)
    config_entry.runtime_data = MagicMock(api=None)

    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_PASSWORD: PASSWORD_2}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_PASSWORD: "invalid_auth"}

    service_password_update_failed.side_effect = None
    service_password_update_failed.return_value.requires_2fa = False
    service_password_update_failed.return_value.requires_2sa = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_PASSWORD: PASSWORD_2}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"


async def test_accept_terms_during_reauth(hass: HomeAssistant) -> None:
    """Test that reauthentication blocked by updated terms can accept them."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)
    config_entry.runtime_data = MagicMock(api=None)

    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=[
            PyiCloudAcceptTermsException("Terms not accepted"),
            MagicMock(requires_2fa=False, requires_2sa=False),
        ],
    ) as service_mock:
        result = await config_entry.start_reauth_flow(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "reauth_confirm"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_PASSWORD: PASSWORD_2}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "accept_terms"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        assert service_mock.call_args.kwargs["accept_terms"] is True

    assert config_entry.data[CONF_PASSWORD] == PASSWORD_2


@pytest.mark.usefixtures("service")
async def test_create_icloud_storage_dir(hass: HomeAssistant) -> None:
    """Test that the iCloud storage directory is created if it does not exist."""
    with (
        patch(
            "homeassistant.components.icloud.config_flow.os.path.exists",
            return_value=False,
        ) as mocked_path,
        patch(
            "homeassistant.components.icloud.config_flow.os.makedirs"
        ) as makedirs_mock,
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_USER},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        assert result["errors"] == {}

        mocked_path.return_value = True

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == CONF_TRUSTED_DEVICE
        makedirs_mock.assert_called_once()


async def test_device_fetch_during_an_outage_keeps_the_session(
    hass: HomeAssistant,
) -> None:
    """Test that iCloud being unavailable is reported without losing the session.

    PyiCloudServiceUnavailable derives straight from PyiCloudException, so it
    misses the handled set and used to escape as an unhandled flow error. It
    is iCloud failing rather than refusing: the stored session is not at fault
    and carries the trust token, so it has to survive the outage.
    """
    with _service_rejecting_the_device_fetch(
        PyiCloudServiceUnavailable("iCloud is unavailable")
    ) as service_mock:
        result = await _submit_user_form(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}
        service_mock.return_value.session.clear_persistence.assert_not_called()

        _recover_device_fetch(service_mock)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_device_fetch_challenge_with_no_route_accepts_an_existing_code(
    hass: HomeAssistant,
) -> None:
    """Test that an unknown delivery route does not discard a live challenge.

    The code may already be displayed on a trusted device, so the flow keeps
    the challenged session and uses pyicloud's existing-code route instead of
    clearing the stored session and asking for the password again.
    """
    with _service_rejecting_the_device_fetch(
        PyiCloud2FARequiredException(USERNAME, Mock(spec=Response)),
        delivery="unknown",
    ) as service_mock:
        result = await _submit_user_form(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "verification_code"

        service = service_mock.return_value
        service.use_existing_trusted_device_code.assert_called_once()
        service.session.clear_persistence.assert_not_called()

        _accept_2fa_code(service)
        _recover_device_fetch(service_mock)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={CONF_VERIFICATION_CODE: "123456"}
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    service.validate_2fa_code.assert_called_once_with("123456")


async def test_device_fetch_unreachable_keeps_the_session(
    hass: HomeAssistant,
) -> None:
    """Test that being unable to reach iCloud reading the devices is reported as such.

    It says nothing about the credentials or the session, which has to
    survive for the trust token it carries.
    """
    with _service_rejecting_the_device_fetch(
        PyiCloudConnectionException(reason="Connection error")
    ) as service_mock:
        result = await _submit_user_form(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}

        _recover_device_fetch(service_mock)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    service_mock.assert_called_once()


async def test_retry_login_unreachable_is_a_connection_error(
    hass: HomeAssistant,
) -> None:
    """Test that iCloud being unreachable on the second login is reported as such.

    The stored session is rejected, so the flow logs in again without it; the
    outage is then not a reason to blame the password or report an unknown
    error.
    """
    retry_service = MagicMock()
    retry_service.authenticate.side_effect = PyiCloudConnectionException(
        reason="Connection error"
    )
    recovered_service = MagicMock(requires_2fa=False, requires_2sa=False)
    recovered_service.devices = [MagicMock()]
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=[
            PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response)),
            retry_service,
            recovered_service,
        ],
    ):
        result = await _submit_user_form(hass)

        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_account_locked_when_logging_in_again_without_the_session(
    hass: HomeAssistant,
) -> None:
    """Test that a locked account found on the password retry gets the same error."""
    retry_service = MagicMock()
    retry_service.authenticate.side_effect = PyiCloudAccountLockedException(
        -20209, Mock(spec=Response)
    )
    recovered_service = MagicMock(requires_2fa=False, requires_2sa=False)
    recovered_service.devices = [MagicMock()]
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=[
            PyiCloudAuthRequiredException(USERNAME, Mock(spec=Response)),
            retry_service,
            recovered_service,
        ],
    ):
        result = await _submit_user_form(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {CONF_PASSWORD: "account_locked"}

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME


async def test_changed_credentials_after_an_outage_are_logged_in_again(
    hass: HomeAssistant,
) -> None:
    """Test that the login kept through an outage is not reused for new credentials.

    The session survives an outage because it carries the trust token, but it
    belongs to the account that was entered. If the user corrects the Apple ID
    or the password on the same form, those have to be validated rather than
    the old login being trusted for them.
    """
    with _service_rejecting_the_device_fetch(
        PyiCloudServiceUnavailable("iCloud is unavailable")
    ) as service_mock:
        result = await _submit_user_form(hass)
        assert result["errors"] == {"base": "cannot_connect"}

        _recover_device_fetch(service_mock)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: "other@me.com", CONF_PASSWORD: "other"},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "other@me.com"
    assert result["result"].unique_id == "other@me.com"
    assert service_mock.call_count == 2
    assert service_mock.call_args.args[:2] == ("other@me.com", "other")


async def test_switching_to_a_configured_account_after_an_outage_is_refused(
    hass: HomeAssistant,
) -> None:
    """Test that the account submitted last is the one checked for duplicates."""
    MockConfigEntry(
        domain=DOMAIN,
        data={**MOCK_CONFIG, CONF_USERNAME: "other@me.com"},
        unique_id="other@me.com",
    ).add_to_hass(hass)

    with _service_rejecting_the_device_fetch(
        PyiCloudServiceUnavailable("iCloud is unavailable")
    ) as service_mock:
        result = await _submit_user_form(hass)
        assert result["type"] is FlowResultType.FORM

        _recover_device_fetch(service_mock)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: "other@me.com", CONF_PASSWORD: "other"},
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_setup_challenge_with_no_route_accepts_an_existing_code(
    hass: HomeAssistant, service_2fa: MagicMock
) -> None:
    """Test that a code already on a device can be entered with no known route."""
    service = service_2fa.return_value
    service.two_factor_delivery_method = "unknown"

    result = await _submit_user_form(hass)
    assert result["step_id"] == "verification_code"
    service.use_existing_trusted_device_code.assert_called_once()

    _accept_2fa_code(service)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "123456"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    service.validate_2fa_code.assert_called_once_with("123456")
    service.session.clear_persistence.assert_not_called()


async def test_reauth_challenge_with_no_route_keeps_the_session(
    hass: HomeAssistant,
) -> None:
    """Test that background-originated reauth can use an existing device code."""
    challenged = MagicMock()
    challenged.requires_2fa = False
    challenged.requires_2sa = False
    challenged.two_factor_delivery_method = "unknown"
    challenged.devices = [MagicMock()]
    _accept_2fa_code(challenged)

    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)
    config_entry.runtime_data = MagicMock(
        api=challenged, requires_verification_code=True
    )

    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "verification_code"
    challenged.use_existing_trusted_device_code.assert_called()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "123456"}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    challenged.validate_2fa_code.assert_called_once_with("123456")
    challenged.session.clear_persistence.assert_not_called()


async def test_failed_new_code_request_keeps_an_existing_code_usable(
    hass: HomeAssistant, service_2fa_failed_request: MagicMock
) -> None:
    """Test that a failed new-code request does not strand an existing challenge."""
    service = service_2fa_failed_request.return_value
    service.two_factor_delivery_method = "unknown"
    _accept_2fa_code(service)

    result = await _submit_user_form(hass)
    assert result["step_id"] == "verification_code"

    service.request_2fa_code.side_effect = PyiCloudAPIResponseException(
        reason="PyiCloud error"
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_REQUEST_NEW_CODE: True}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "verification_code"
    assert result["errors"] == {"base": "send_verification_code"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "123456"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    service.use_existing_trusted_device_code.assert_called()
    service.session.clear_persistence.assert_not_called()


async def test_sms_challenge_does_not_use_a_trusted_device_code(
    hass: HomeAssistant, service_2fa: MagicMock
) -> None:
    """Test that a known SMS route keeps its own verifier."""
    service = service_2fa.return_value
    service.two_factor_delivery_method = "sms"

    result = await _submit_user_form(hass)
    assert result["step_id"] == "verification_code"
    service.use_existing_trusted_device_code.assert_not_called()

    _accept_2fa_code(service)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "123456"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    service.validate_2fa_code.assert_called_once_with("123456")


class _SpentChallenge(PyiCloudTrustedDeviceVerificationException):
    """The challenge-exhausted signal added by the library retry fix."""


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            PyiCloudAPIResponseException("Server error", 502), id="api-response"
        ),
        pytest.param(HTTPError(response=MagicMock(status_code=503)), id="http-error"),
    ],
)
async def test_login_server_failure_is_not_a_rejected_password(
    hass: HomeAssistant, error: Exception
) -> None:
    """Test that a 5xx during sign-in is an outage, not invalid credentials."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=error,
    ):
        result = await _submit_user_form(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "cannot_connect"}

    working = MagicMock()
    working.requires_2fa = False
    working.requires_2sa = False
    working.devices = [MagicMock()]
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        return_value=working,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME


async def test_device_fetch_server_error_keeps_the_session(hass: HomeAssistant) -> None:
    """Test that a 5xx reading the devices does not discard the stored session."""
    with _service_rejecting_the_device_fetch(
        PyiCloudAPIResponseException("Server error", 503)
    ) as service_mock:
        result = await _submit_user_form(hass)
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_connect"}
        service_mock.return_value.session.clear_persistence.assert_not_called()

        _recover_device_fetch(service_mock)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME


async def test_spent_challenge_requests_a_replacement_code(
    hass: HomeAssistant,
    service_2fa: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test that an expired challenge gets a new code instead of a legacy verifier."""
    monkeypatch.setattr(
        config_flow_module, "_CHALLENGE_REQUIRED_ERROR", _SpentChallenge
    )
    service = service_2fa.return_value
    service.validate_2fa_code.side_effect = _SpentChallenge("challenge consumed")
    service.request_2fa_code.return_value = True

    result = await _submit_user_form(hass)
    assert result["step_id"] == "verification_code"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "123456"}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "verification_code"
    assert result["errors"] == {"base": "verification_code_expired"}
    service.request_2fa_code.assert_called_once()
    service.validate_verification_code.assert_not_called()
    service.session.clear_persistence.assert_not_called()

    def _accept_replacement(code: str) -> bool:
        service.requires_2fa = False
        service.requires_2sa = False
        return True

    service.validate_2fa_code.side_effect = _accept_replacement
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_VERIFICATION_CODE: "654321"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME


async def test_login_api_error_without_a_server_status_is_reported(
    hass: HomeAssistant,
) -> None:
    """Test that a non-auth, non-server API error clears the unusable login."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        side_effect=PyiCloudAPIResponseException("Bad request", 400),
    ):
        result = await _submit_user_form(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "unknown"}

    working = MagicMock()
    working.requires_2fa = False
    working.requires_2sa = False
    working.devices = [MagicMock()]
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService",
        return_value=working,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME


def _security_key(name: str | None) -> MagicMock:
    """Return a mock FIDO2 device."""
    key = MagicMock()
    key.descriptor.product_name = name
    return key


@pytest.fixture(name="service_security_key")
def mock_controller_security_key_service():
    """Mock a service that asks for a security key."""
    with patch(
        "homeassistant.components.icloud.config_flow.PyiCloudService"
    ) as service_mock:
        api = service_mock.return_value
        api.requires_2fa = True
        api.requires_2sa = True
        api.two_factor_delivery_method = "security_key"
        api.security_key_names = ["YubiKey"]
        api.fido2_devices = [_security_key("YubiKey 5")]

        def _confirm_security_key(key: MagicMock, *, event: Event) -> None:
            api.requires_2fa = False
            api.requires_2sa = False

        api.confirm_security_key = Mock(side_effect=_confirm_security_key)
        yield service_mock


async def _start_security_key_flow(hass: HomeAssistant) -> ConfigFlowResult:
    """Sign in until the security key step is shown."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_SECURITY_KEY
    return result


async def test_security_key_success(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test signing in with a security key."""
    result = await _start_security_key_flow(hass)
    assert result["errors"] == {}
    assert result["description_placeholders"]["key_names"] == "YubiKey"
    assert CONF_SECURITY_KEY not in result["data_schema"].schema

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    assert result["data"][CONF_USERNAME] == USERNAME
    api = service_security_key.return_value
    api.confirm_security_key.assert_called_once()
    assert api.confirm_security_key.call_args.args == (api.fido2_devices[0],)
    assert isinstance(api.confirm_security_key.call_args.kwargs["event"], Event)
    api.authenticate.assert_not_called()


async def test_security_key_choose_key(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test choosing between several connected security keys."""
    api = service_security_key.return_value
    api.fido2_devices = [_security_key("YubiKey 5"), _security_key(None)]

    result = await _start_security_key_flow(hass)
    assert result["data_schema"]({}) == {CONF_SECURITY_KEY: 0}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_SECURITY_KEY: 1}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    assert api.confirm_security_key.call_args.args == (api.fido2_devices[1],)


async def test_security_key_not_connected(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test submitting the security key step without a key connected."""
    api = service_security_key.return_value
    api.fido2_devices = []

    result = await _start_security_key_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_security_key"}
    api.confirm_security_key.assert_not_called()

    api.fido2_devices = [_security_key("YubiKey 5")]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME


def _time_out(key: MagicMock, *, event: Event) -> None:
    """Act like nobody touched the key before the timeout."""
    event.set()
    raise PyiCloudSecurityKeyTimeoutException("Not touched")


def _refuse(key: MagicMock, *, event: Event) -> None:
    """Act like the key refused to sign."""
    raise PyiCloudSecurityKeyException("Refused")


def _apple_rejects(key: MagicMock, *, event: Event) -> None:
    """Act like Apple rejected the signature."""
    raise PyiCloudAPIResponseException("Rejected")


def _not_trusted(key: MagicMock, *, event: Event) -> None:
    """Act like Apple accepted the signature but still wants 2FA."""


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        pytest.param(_time_out, "security_key_timeout", id="timeout"),
        pytest.param(_refuse, "security_key_failed", id="key_refused"),
        pytest.param(_apple_rejects, "security_key_failed", id="apple_rejected"),
        pytest.param(_not_trusted, "security_key_failed", id="not_trusted"),
    ],
)
async def test_security_key_error_then_retry(
    hass: HomeAssistant,
    service_security_key: MagicMock,
    side_effect: Callable[..., None],
    error: str,
) -> None:
    """Test a failed security key sign-in can be retried with a new challenge."""
    api = service_security_key.return_value
    confirm = api.confirm_security_key.side_effect
    api.confirm_security_key.side_effect = side_effect

    result = await _start_security_key_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_SECURITY_KEY
    assert result["errors"] == {"base": error}

    api.confirm_security_key.side_effect = confirm
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    api.authenticate.assert_called_once_with(force_refresh=True)


async def test_security_key_new_challenge_fails(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test an error asking Apple for a new security key challenge."""
    api = service_security_key.return_value
    confirm = api.confirm_security_key.side_effect
    api.confirm_security_key.side_effect = _refuse
    api.authenticate.side_effect = PyiCloudAPIResponseException("Unavailable")

    result = await _start_security_key_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "security_key_failed"}
    api.confirm_security_key.assert_called_once()

    api.authenticate.side_effect = None
    api.confirm_security_key.side_effect = confirm
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME


@pytest.mark.parametrize(
    ("error", "step_id", "errors", "recovery_input", "logins"),
    [
        pytest.param(
            PyiCloudFailedLoginException(msg="Password changed"),
            "user",
            {CONF_PASSWORD: "invalid_auth"},
            {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
            2,
            id="invalid_auth",
        ),
        pytest.param(
            PyiCloudAccountLockedException(-20209, Mock(spec=Response)),
            "user",
            {CONF_PASSWORD: "account_locked"},
            {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
            2,
            id="locked",
        ),
        pytest.param(
            PyiCloudConnectionException(reason="Offline"),
            "user",
            {"base": "cannot_connect"},
            {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
            1,
            id="cannot_connect",
        ),
        pytest.param(
            HTTPError(response=MagicMock(status_code=503)),
            "user",
            {"base": "cannot_connect"},
            {CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
            1,
            id="http_error",
        ),
        pytest.param(
            PyiCloudAcceptTermsException("Terms not accepted"),
            "accept_terms",
            {},
            {},
            2,
            id="terms",
        ),
    ],
)
@pytest.mark.parametrize(
    "failing_call",
    [
        pytest.param("authenticate", id="new_challenge"),
        pytest.param("confirm_security_key", id="answer"),
    ],
)
async def test_security_key_login_error(
    hass: HomeAssistant,
    service_security_key: MagicMock,
    error: Exception,
    step_id: str,
    errors: dict[str, str],
    recovery_input: dict[str, str],
    logins: int,
    failing_call: str,
) -> None:
    """Test login errors during the security key step leave the key form."""
    api = service_security_key.return_value
    confirm = api.confirm_security_key.side_effect
    api.confirm_security_key.side_effect = _refuse

    result = await _start_security_key_flow(hass)
    # The first answer fails so that the retry asks Apple for a new challenge.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    getattr(api, failing_call).side_effect = error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step_id
    assert result["errors"] == errors

    api.authenticate.side_effect = None
    api.confirm_security_key.side_effect = confirm
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=recovery_input
    )
    assert result["step_id"] == CONF_SECURITY_KEY
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    # A refused login starts over, while an outage keeps the session.
    assert service_security_key.call_count == logins


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(
            PyiCloudAPIResponseException("Server error", 503), id="api_response"
        ),
        pytest.param(PyiCloudServiceUnavailable("Unavailable"), id="unavailable"),
    ],
)
@pytest.mark.parametrize(
    "failing_call",
    [
        pytest.param("authenticate", id="new_challenge"),
        pytest.param("confirm_security_key", id="answer"),
    ],
)
async def test_security_key_server_error(
    hass: HomeAssistant,
    service_security_key: MagicMock,
    error: Exception,
    failing_call: str,
) -> None:
    """Test an Apple outage is not reported as a rejected security key."""
    api = service_security_key.return_value
    confirm = api.confirm_security_key.side_effect
    api.confirm_security_key.side_effect = _refuse

    result = await _start_security_key_flow(hass)
    # The first answer fails so that the retry asks Apple for a new challenge.
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    getattr(api, failing_call).side_effect = error
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_SECURITY_KEY
    assert result["errors"] == {"base": "cannot_connect"}

    api.authenticate.side_effect = None
    api.confirm_security_key.side_effect = confirm
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert service_security_key.call_count == 1


async def test_security_key_new_challenge_reported_as_2fa_status(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test a 2FA status while asking for a new challenge is still a challenge."""
    api = service_security_key.return_value
    confirm = api.confirm_security_key.side_effect
    api.confirm_security_key.side_effect = _refuse
    api.authenticate.side_effect = PyiCloudAPIResponseException(
        "2FA required", AppleAuthError.TWO_FACTOR_REQUIRED
    )

    result = await _start_security_key_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["errors"] == {"base": "security_key_failed"}

    api.confirm_security_key.side_effect = confirm
    api.requires_2fa = False
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME


async def test_security_key_unplugged_before_submit(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test choosing a key that was unplugged after the form was shown."""
    api = service_security_key.return_value
    api.fido2_devices = [_security_key("YubiKey 5"), _security_key("YubiKey 5C")]

    result = await _start_security_key_flow(hass)
    api.fido2_devices = api.fido2_devices[:1]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={CONF_SECURITY_KEY: 1}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_SECURITY_KEY
    assert result["errors"] == {"base": "security_key_disconnected"}
    assert CONF_SECURITY_KEY not in result["data_schema"].schema
    api.confirm_security_key.assert_not_called()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_security_key_wait_is_released(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test the key wait is released once the step is done with it."""
    api = service_security_key.return_value

    result = await _start_security_key_flow(hass)
    await hass.config_entries.flow.async_configure(result["flow_id"], user_input={})

    assert api.confirm_security_key.call_args.kwargs["event"].is_set()


async def test_security_key_reauth(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test reauthentication asks Apple for a new security key challenge."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)
    api = service_security_key.return_value
    config_entry.runtime_data = MagicMock(api=api, requires_verification_code=False)

    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_SECURITY_KEY

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    api.authenticate.assert_called_once_with(force_refresh=True)
    api.confirm_security_key.assert_called_once()


async def test_security_key_reauth_no_longer_needed(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test reauthentication when the new sign-in no longer needs a key."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)
    api = service_security_key.return_value
    config_entry.runtime_data = MagicMock(api=api, requires_verification_code=False)

    def _authenticate(force_refresh: bool) -> None:
        api.requires_2fa = False
        api.requires_2sa = False

    api.authenticate.side_effect = _authenticate

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    api.confirm_security_key.assert_not_called()


async def test_security_key_reauth_no_longer_needed_without_a_key(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test a new sign-in that needs no key does not ask for one."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)
    api = service_security_key.return_value
    api.fido2_devices = []
    config_entry.runtime_data = MagicMock(api=api, requires_verification_code=False)

    def _authenticate(force_refresh: bool) -> None:
        api.requires_2fa = False
        api.requires_2sa = False

    api.authenticate.side_effect = _authenticate

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    api.confirm_security_key.assert_not_called()


async def test_security_key_reauth_connect_key_after_new_challenge(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test the new challenge is kept while the user connects a key."""
    config_entry = MockConfigEntry(
        domain=DOMAIN, data=MOCK_CONFIG, entry_id="test", unique_id=USERNAME
    )
    config_entry.add_to_hass(hass)
    api = service_security_key.return_value
    api.fido2_devices = []
    config_entry.runtime_data = MagicMock(api=api, requires_verification_code=False)

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_security_key"}
    api.authenticate.assert_called_once_with(force_refresh=True)

    api.fido2_devices = [_security_key("YubiKey 5")]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    api.authenticate.assert_called_once_with(force_refresh=True)
    api.confirm_security_key.assert_called_once()


async def test_security_key_when_reading_devices_is_challenged(
    hass: HomeAssistant, service_security_key: MagicMock
) -> None:
    """Test a challenge raised while reading devices asks for the security key."""
    api = service_security_key.return_value
    api.requires_2fa = False
    api.requires_2sa = False
    devices = PropertyMock(
        side_effect=[PyiCloud2FARequiredException(USERNAME, Response()), {"x": 1}]
    )
    type(api).devices = devices

    def _confirm_security_key(key: MagicMock, *, event: Event) -> None:
        """Accept the key without changing what the service reports."""

    api.confirm_security_key.side_effect = _confirm_security_key

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_USERNAME: USERNAME, CONF_PASSWORD: PASSWORD},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == CONF_SECURITY_KEY

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == USERNAME
    api.confirm_security_key.assert_called_once()
