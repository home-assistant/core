"""Log in the way the current Ecovacs app does: login2 and a risk check.

Since late November 2026 the device verification the library implements no
longer works: ``user/sendEmailVerifyCode`` with ``EMAIL_VERIFY_DEVICE``
answers ``0003`` "Parameter error" for every account, so no code is sent and
a new client cannot finish setting up (home-assistant/core#194725). The same
answer reaches ecovacs-deebot.js, so it is the server, not this library.

The Ecovacs app (3.16.1) logs in through ``v2/user/login2`` instead, with the
account and the plain password RSA-encrypted. A login from an unknown device
answers ``loginResult: HIGH_RISK`` and a ``riskTicket``; the emailed code is
then requested as ``EMAIL_LOGIN_RISK_CHECK``, which answers a ``verifyId``,
and checked with ``v2/user/loginByRiskVerify``, which answers the usual
``uid``/``accessToken`` pair. From there the login ends the way every other
one does, through ``__complete_login``.

This is DeebotUniverse/client.py#1920 (open at the time of writing) applied
on the instance, the way ``authentication.py`` backports #1743: the three
public members of ``_AuthClient`` are replaced, and everything they need —
encryption, signing, the response handling — is the library's own, reached
by its mangled name at call time. ``test_login2.py`` pins those names.

Confirmed against the real servers on 2026-12-12 with an Italian account
(gl-it-api): login2 answered HIGH_RISK, the code arrived, loginByRiskVerify
answered the account pair, and the entry has renewed from that pair since.

China keeps the library's own login: the app's login2 there was not looked
at, and its login endpoint is a different one already.
"""

# The patch intentionally accesses deebot-client internals for compatibility.
# ruff: noqa: SLF001

from collections.abc import Awaitable, Callable
import logging
from typing import Any, cast
from urllib.parse import urljoin

from deebot_client.authentication import _AuthClient
from deebot_client.const import COUNTRY_CHINA
from deebot_client.exceptions import (
    AuthenticationError,
    DeviceVerificationRequiredError,
    InvalidAuthenticationError,
)
from deebot_client.models import Credentials

_LOGGER = logging.getLogger(__name__)

# The version the app that answers this flow reports. The library sends
# 3.14.0; the PR upstream moves every request to 3.16.1, and so does this.
APP_VERSION = "3.16.1"

_V2_PATH_FORMAT = (
    "/v2/private/{country}/{lang}/{deviceId}/{appCode}/{appVersion}"
    "/{channel}/{deviceType}/{endpoint}"
)

# The private api of user/* requests is signed with the library's client key.
# Not importable under a stable name, so repeated here as the PR does.
_CLIENT_KEY = "1520391301804"
_CLIENT_SECRET = "6c319b2a5cd3e66e39159c2e28f2fce9"

_PREFIX = "_AuthClient__"

# The library members this module reaches, all looked up when a call is made
# so that a test can stub them on the instance after the patch is in place.
REQUIRED_MEMBERS = (
    f"{_PREFIX}encrypt_account",
    f"{_PREFIX}sign",
    f"{_PREFIX}request_metadata",
    f"{_PREFIX}do_auth_response",
    f"{_PREFIX}expect_dict",
    f"{_PREFIX}call_private_api",
    f"{_PREFIX}complete_login",
    "login",
    "request_device_verification_code",
    "verify_device",
)


def missing_login2_members() -> tuple[str, ...]:
    """Return the ``_AuthClient`` members this patch needs and does not find."""
    return tuple(name for name in REQUIRED_MEMBERS if not hasattr(_AuthClient, name))


def install_login2(client: _AuthClient, password: str) -> None:
    """Switch one auth client to login2 and the email risk check."""
    if client._config.country == COUNTRY_CHINA:
        return

    client._meta["appVersion"] = APP_VERSION

    def private(name: str) -> Any:
        return getattr(client, f"{_PREFIX}{name}")

    # Kept for the paths this flow has nothing to add to: a device
    # verification the server asked for without a risk ticket.
    library_request_code = client.request_device_verification_code
    library_verify_device = client.verify_device

    # A risk ticket from login2, and the verifyId of the code sent for it.
    risk: dict[str, str | None] = {"ticket": None, "verify_id": None}

    async def call_v2(endpoint: str, params: dict[str, str | int]) -> Any:
        meta = client._meta
        url = urljoin(
            client._config.login_url,
            _V2_PATH_FORMAT.format(endpoint=endpoint, **meta),
        )
        signed = private("sign")(
            {**params, **private("request_metadata")()},
            meta,
            _CLIENT_KEY,
            _CLIENT_SECRET,
        )
        return await private("do_auth_response")(url, signed)

    async def encrypt(value: str) -> str:
        encrypt_account = cast(
            Callable[[str], Awaitable[str]], private("encrypt_account")
        )
        return await encrypt_account(value)

    async def login() -> Credentials:
        """Log in with login2; raise for the risk check a new device gets."""
        _LOGGER.debug("Performing login2")
        response = await call_v2(
            "user/login2",
            {
                "encryptAccount": await encrypt(client._account_id),
                "encryptPwd": await encrypt(password),
            },
        )
        data = private("expect_dict")(response, "Invalid login2 response")
        result = data.get("loginResult")
        if result == "HIGH_RISK" and isinstance(ticket := data.get("riskTicket"), str):
            risk["ticket"] = ticket
            risk["verify_id"] = None
            msg = f"Login verification required ({data.get('loginRiskScene')})"
            raise DeviceVerificationRequiredError(msg)
        if result != "SUCCESS":
            msg = f"Login rejected ({result})"
            raise InvalidAuthenticationError(msg)
        complete_login = cast(
            Callable[[dict[str, Any], str], Awaitable[Credentials]],
            private("complete_login"),
        )
        return await complete_login(data, "Invalid login2 response")

    async def request_device_verification_code() -> None:
        """Ask for the emailed code of the pending risk check."""
        if risk["ticket"] is None:
            await library_request_code()
            return
        response = await private("call_private_api")(
            "user/sendEmailVerifyCode",
            {
                "encryptEmail": await encrypt(client._account_id),
                "verifyType": "EMAIL_LOGIN_RISK_CHECK",
                "supportChar": "N",
                "isForce": "N",
            },
        )
        if isinstance(response, dict) and isinstance(
            verify_id := response.get("verifyId"), str
        ):
            risk["verify_id"] = verify_id
            return
        raise AuthenticationError("Invalid risk verification response")

    async def verify_device(verification_code: str) -> Credentials:
        """Complete the risk check with the emailed code."""
        ticket, verify_id = risk["ticket"], risk["verify_id"]
        if ticket is None or verify_id is None:
            return await library_verify_device(verification_code)
        response = await call_v2(
            "user/loginByRiskVerify",
            {
                "riskTicket": ticket,
                "encryptEmail": await encrypt(client._account_id),
                "verifyId": verify_id,
                "verifyCode": verification_code.strip(),
            },
        )
        complete_login = cast(
            Callable[[dict[str, Any], str], Awaitable[Credentials]],
            private("complete_login"),
        )
        credentials = await complete_login(
            response, "Invalid loginByRiskVerify response"
        )
        risk["ticket"] = risk["verify_id"] = None
        return credentials

    client.login = login  # type: ignore[method-assign]
    client.request_device_verification_code = request_device_verification_code  # type: ignore[method-assign]
    client.verify_device = verify_device  # type: ignore[method-assign]
