"""Auth provider that validates credentials via an external command."""

import asyncio
from collections.abc import Mapping
import logging
import os
from typing import Any, override
from weakref import WeakValueDictionary

import probatio

from homeassistant.const import CONF_COMMAND
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError

from ..models import AuthFlowContext, AuthFlowResult, Credentials, UserMeta
from . import AUTH_PROVIDER_SCHEMA, AUTH_PROVIDERS, AuthProvider, MfaLoginFlow

CONF_ARGS = "args"
CONF_META = "meta"

CONFIG_SCHEMA = AUTH_PROVIDER_SCHEMA.extend(
    {
        probatio.Required(CONF_COMMAND): probatio.All(
            str, os.path.normpath, msg="must be an absolute path"
        ),
        probatio.Optional(CONF_ARGS, default=None): probatio.Any(
            probatio.DefaultTo(list), [str]
        ),
        probatio.Optional(CONF_META, default=False): bool,
    },
    extra=probatio.PREVENT_EXTRA,
)

_LOGGER = logging.getLogger(__name__)


class InvalidAuthError(HomeAssistantError):
    """Raised when authentication with given credentials fails."""


@AUTH_PROVIDERS.register("command_line")
class CommandLineAuthProvider(AuthProvider):
    """Auth provider validating credentials by calling a command."""

    DEFAULT_TITLE = "Command Line Authentication"

    # which keys to accept from a program's stdout
    ALLOWED_META_KEYS = (
        "name",
        "group",
        "local_only",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Extend parent's __init__.

        Adds self._user_meta dictionary to hold the user-specific
        attributes provided by external programs.
        """
        super().__init__(*args, **kwargs)
        self._user_meta: dict[str, dict[str, Any]] = {}
        # Credentials removed per username, so a command that was still running
        # when they were removed can't sign the username in.
        self._removals: dict[str, int] = {}
        # An auth code for new credentials can be redeemed up to 10 minutes after
        # sign in. Removing credentials of the username revokes them from here.
        self._issued_credentials: WeakValueDictionary[str, Credentials] = (
            WeakValueDictionary()
        )

    @override
    async def async_login_flow(
        self, context: AuthFlowContext | None
    ) -> CommandLineLoginFlow:
        """Return a flow to login."""
        return CommandLineLoginFlow(self)

    async def async_validate_login(self, username: str, password: str) -> None:
        """Validate a username and password."""
        env = {"username": username, "password": password}
        removals = self._removals.get(username)
        try:
            process = await asyncio.create_subprocess_exec(
                self.config[CONF_COMMAND],
                *self.config[CONF_ARGS],
                env=env,
                stdout=asyncio.subprocess.PIPE if self.config[CONF_META] else None,
                close_fds=False,  # required for posix_spawn
            )
            stdout, _ = await process.communicate()
        except OSError as err:
            # happens when command doesn't exist or permission is denied
            _LOGGER.error("Error while authenticating %r: %s", username, err)
            raise InvalidAuthError from err

        if process.returncode != 0:
            _LOGGER.error(
                "User %r failed to authenticate, command exited with code %d",
                username,
                process.returncode,
            )
            raise InvalidAuthError

        # The command may have answered for credentials removed while it ran.
        if self._removals.get(username) != removals:
            raise InvalidAuthError

        if self.config[CONF_META]:
            meta: dict[str, str] = {}
            for _line in stdout.splitlines():
                try:
                    line = _line.decode().lstrip()
                except ValueError:
                    # malformed line
                    continue
                if line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip()
                if key in self.ALLOWED_META_KEYS:
                    meta[key] = value
            self._user_meta[username] = meta

    @override
    async def async_get_or_create_credentials(
        self, flow_result: Mapping[str, str]
    ) -> Credentials:
        """Get credentials based on the flow result."""
        username = flow_result["username"]
        for credential in await self.async_credentials():
            if credential.data["username"] == username:
                return credential

        credentials = self.async_create_credentials({"username": username})
        self._issued_credentials[credentials.id] = credentials
        return credentials

    @callback
    @override
    def async_login_exists(self, credentials: Credentials) -> bool:
        """Return if no credentials of the username were removed since issuing these."""
        return self._issued_credentials.get(credentials.id) is credentials

    @override
    async def async_will_remove_credentials(self, credentials: Credentials) -> None:
        """Make logins of the username that are checked or issued stale."""
        username = credentials.data["username"]
        self._removals[username] = self._removals.get(username, 0) + 1
        for credentials_id, issued in list(self._issued_credentials.items()):
            if issued.data["username"] == username:
                self._issued_credentials.pop(credentials_id, None)

    @override
    async def async_user_meta_for_credentials(
        self, credentials: Credentials
    ) -> UserMeta:
        """Return extra user metadata for credentials.

        Currently, supports name, group and local_only.
        """
        meta = self._user_meta.get(credentials.data["username"], {})
        return UserMeta(
            name=meta.get("name"),
            is_active=True,
            group=meta.get("group"),
            local_only=meta.get("local_only") == "true",
        )


class CommandLineLoginFlow(MfaLoginFlow[CommandLineAuthProvider]):
    """Handler for the login flow."""

    @override
    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> AuthFlowResult:
        """Handle the step of the form."""
        errors = {}

        if user_input is not None:
            user_input["username"] = user_input["username"].strip()
            try:
                await self._auth_provider.async_validate_login(
                    user_input["username"], user_input["password"]
                )
            except InvalidAuthError:
                errors["base"] = "invalid_auth"

            if not errors:
                user_input.pop("password")
                return await self.async_finish(user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required("username"): str,
                    probatio.Required("password"): str,
                }
            ),
            errors=errors,
        )
