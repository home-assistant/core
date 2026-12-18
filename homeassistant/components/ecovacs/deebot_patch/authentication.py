"""Password-free renewal and login2 compatibility for Ecovacs."""

from typing import Any

from deebot_client.authentication import Authenticator
from deebot_client.models import AccountCredentials

from . import _fail
from .login2 import install_login2, missing_login2_members


class AccountAuthenticator(Authenticator):
    """Authenticator that uses login2 for cloud password logins."""

    def __init__(
        self,
        *args: Any,
        account_credentials: AccountCredentials | None = None,
        password: str | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialize the native authenticator and optionally install login2."""
        super().__init__(
            *args,
            account_credentials=account_credentials,
            **kwargs,
        )

        # The native authenticator already handles account_credentials,
        # login_with_account, persistence callbacks, and password fallback.
        # Only the cloud password endpoint needs the login2 compatibility flow.
        if password is None:
            return

        if missing := missing_login2_members():
            _fail(
                f"deebot_client.authentication._AuthClient has no "
                f"{', '.join(missing)} for the login2 patch"
            )
        install_login2(self._auth_client, password)
