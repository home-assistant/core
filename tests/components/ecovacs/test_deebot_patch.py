"""Test the Ecovacs authentication compatibility patch."""

from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock, patch

from deebot_client.authentication import _AuthClient
from deebot_client.const import COUNTRY_CHINA
from deebot_client.exceptions import (
    AuthenticationError,
    DeviceVerificationRequiredError,
    InvalidAuthenticationError,
)
from deebot_client.models import AccountCredentials, Credentials
import pytest

from homeassistant.components.ecovacs.deebot_patch.authentication import (
    AccountAuthenticator,
)
from homeassistant.components.ecovacs.deebot_patch.login2 import install_login2


@pytest.fixture
def auth_client() -> SimpleNamespace:
    """Return an auth client with the private library methods exposed."""
    client = SimpleNamespace(
        _account_id="user@example.com",
        _config=SimpleNamespace(
            country="it",
            lang="EN",
            deviceId="device-id",
            appCode="global_e",
            appVersion="3.14.0",
            channel="google_play",
            deviceType="1",
            login_url="https://example.test/",
        ),
        _meta={
            "country": "it",
            "lang": "EN",
            "deviceId": "device-id",
            "appCode": "global_e",
            "appVersion": "3.14.0",
            "channel": "google_play",
            "deviceType": "1",
        },
    )
    client._AuthClient__encrypt_account = AsyncMock(
        side_effect=lambda value: f"encrypted:{value}"
    )
    client._AuthClient__sign = Mock(side_effect=lambda params, *_: params)
    client._AuthClient__request_metadata = Mock(return_value={"timestamp": "1"})
    client._AuthClient__do_auth_response = AsyncMock()
    client._AuthClient__expect_dict = Mock(side_effect=lambda response, _: response)
    client._AuthClient__call_private_api = AsyncMock()
    client._AuthClient__complete_login = AsyncMock(
        return_value=Credentials("token", "user", 0)
    )
    client.login = AsyncMock(return_value=Credentials("old", "user", 0))
    client.request_device_verification_code = AsyncMock()
    client.verify_device = AsyncMock(return_value=Credentials("old", "user", 0))
    return client


@pytest.mark.asyncio
async def test_login2_success(auth_client: SimpleNamespace) -> None:
    """Complete a normal login2 response."""
    auth_client._AuthClient__do_auth_response.return_value = {
        "loginResult": "SUCCESS",
        "uid": "user",
        "accessToken": "token",
    }
    install_login2(cast(_AuthClient, auth_client), "password")

    credentials = await auth_client.login()

    assert credentials == Credentials("token", "user", 0)
    assert auth_client._meta["appVersion"] == "3.16.1"
    auth_client._AuthClient__complete_login.assert_awaited_once()


@pytest.mark.asyncio
async def test_login2_rejected(auth_client: SimpleNamespace) -> None:
    """Raise an authentication error for a rejected login2 response."""
    auth_client._AuthClient__do_auth_response.return_value = {"loginResult": "FAIL"}
    install_login2(cast(_AuthClient, auth_client), "password")

    with pytest.raises(InvalidAuthenticationError, match="Login rejected"):
        await auth_client.login()


@pytest.mark.asyncio
async def test_login2_risk_verification(auth_client: SimpleNamespace) -> None:
    """Request and complete the email risk verification flow."""
    auth_client._AuthClient__do_auth_response.side_effect = [
        {"loginResult": "HIGH_RISK", "riskTicket": "ticket"},
        {"uid": "user", "accessToken": "token"},
    ]
    auth_client._AuthClient__call_private_api.return_value = {"verifyId": "verify-id"}
    install_login2(cast(_AuthClient, auth_client), "password")

    with pytest.raises(DeviceVerificationRequiredError):
        await auth_client.login()

    await auth_client.request_device_verification_code()
    auth_client._AuthClient__call_private_api.assert_awaited_once_with(
        "user/sendEmailVerifyCode",
        {
            "encryptEmail": "encrypted:user@example.com",
            "verifyType": "EMAIL_LOGIN_RISK_CHECK",
            "supportChar": "N",
            "isForce": "N",
        },
    )

    credentials = await auth_client.verify_device(" 123456 ")

    assert credentials == Credentials("token", "user", 0)
    call = auth_client._AuthClient__do_auth_response.await_args_list[-1]
    assert call.args[1]["verifyCode"] == "123456"


@pytest.mark.asyncio
async def test_login2_rejects_missing_verify_id(auth_client: SimpleNamespace) -> None:
    """Reject a risk-code response without a verify ID."""
    auth_client._AuthClient__do_auth_response.return_value = {
        "loginResult": "HIGH_RISK",
        "riskTicket": "ticket",
    }
    auth_client._AuthClient__call_private_api.return_value = {}
    install_login2(cast(_AuthClient, auth_client), "password")

    with pytest.raises(DeviceVerificationRequiredError):
        await auth_client.login()
    with pytest.raises(AuthenticationError, match="Invalid risk verification"):
        await auth_client.request_device_verification_code()


@pytest.mark.asyncio
async def test_login2_falls_back_to_library_verification(
    auth_client: SimpleNamespace,
) -> None:
    """Use the library verification flow when there is no risk ticket."""
    original_request = auth_client.request_device_verification_code
    original_verify = auth_client.verify_device
    install_login2(cast(_AuthClient, auth_client), "password")

    await auth_client.request_device_verification_code()
    await auth_client.verify_device("1234")

    original_request.assert_awaited_once()
    original_verify.assert_awaited_once_with("1234")


@pytest.mark.asyncio
async def test_login2_is_not_installed_for_china(
    auth_client: SimpleNamespace,
) -> None:
    """Keep the library authentication for China."""
    auth_client._config.country = COUNTRY_CHINA
    original_login = auth_client.login
    install_login2(cast(_AuthClient, auth_client), "password")

    assert auth_client.login is original_login
    assert auth_client._meta["appVersion"] == "3.14.0"


def test_account_authenticator_uses_native_account_credentials() -> None:
    """Pass stored account credentials to the native authenticator."""
    auth_client = Mock()

    with (
        patch(
            "homeassistant.components.ecovacs.deebot_patch.authentication.Authenticator.__init__",
        ) as native_init,
        patch.object(AccountAuthenticator, "_auth_client", auth_client, create=True),
        patch(
            "homeassistant.components.ecovacs.deebot_patch.authentication.missing_login2_members",
            return_value=(),
        ),
        patch(
            "homeassistant.components.ecovacs.deebot_patch.authentication.install_login2"
        ) as install,
    ):
        account = AccountCredentials("token", "user")
        AccountAuthenticator(
            "config", "user", "hash", account_credentials=account, password="pw"
        )

    native_init.assert_called_once_with(
        "config", "user", "hash", account_credentials=account
    )
    install.assert_called_once_with(auth_client, "pw")
