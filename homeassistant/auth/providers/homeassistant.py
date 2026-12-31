"""Home Assistant auth provider."""

import asyncio
import base64
from collections.abc import Mapping
from contextlib import suppress
from typing import Any, cast, override

import bcrypt
import probatio

from homeassistant.const import CONF_ID
from homeassistant.core import DOMAIN as HOMEASSISTANT_DOMAIN, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from ..models import AuthFlowContext, AuthFlowResult, Credentials, User, UserMeta
from . import (
    AUTH_PROVIDER_SCHEMA,
    AUTH_PROVIDERS,
    AuthProvider,
    InvalidStepUpError,
    MfaLoginFlow,
)

STORAGE_VERSION = 1
STORAGE_KEY = "auth_provider.homeassistant"


def _disallow_id(conf: dict[str, Any]) -> dict[str, Any]:
    """Disallow ID in config."""
    if CONF_ID in conf:
        raise probatio.Invalid("ID is not allowed for the homeassistant auth provider.")

    return conf


CONFIG_SCHEMA = probatio.All(AUTH_PROVIDER_SCHEMA, _disallow_id)


@callback
def async_get_provider(hass: HomeAssistant) -> HassAuthProvider:
    """Get the provider."""
    for prv in hass.auth.auth_providers:
        if prv.type == "homeassistant":
            return cast(HassAuthProvider, prv)

    raise RuntimeError("Provider not found")


class InvalidAuth(HomeAssistantError):
    """Raised when we encounter invalid authentication."""


class InvalidUser(HomeAssistantError):
    """Raised when invalid user is specified.

    Will not be raised when validating authentication.
    """

    def __init__(
        self,
        *args: object,
        translation_key: str | None = None,
        translation_placeholders: dict[str, str] | None = None,
    ) -> None:
        """Initialize exception."""
        super().__init__(
            *args,
            translation_domain="auth",
            translation_key=translation_key,
            translation_placeholders=translation_placeholders,
        )


class InvalidUsername(InvalidUser):
    """Raised when invalid username is specified.

    Will not be raised when validating authentication.
    """


class Data:
    """Hold the user data."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the user data store."""
        self.hass = hass
        self._store = Store[dict[str, list[dict[str, str]]]](
            hass,
            STORAGE_VERSION,
            STORAGE_KEY,
            private=True,
            atomic_writes=True,
            owner=HOMEASSISTANT_DOMAIN,
        )
        self._data: dict[str, list[dict[str, str]]] | None = None

    @callback
    def normalize_username(self, username: str) -> str:
        """Normalize a username based on the mode."""
        return username.strip().casefold()

    async def async_load(self) -> None:
        """Load stored data."""
        if (data := await self._store.async_load()) is None:
            data = cast(dict[str, list[dict[str, str]]], {"users": []})

        self._data = data

    @property
    def users(self) -> list[dict[str, str]]:
        """Return users."""
        assert self._data is not None
        return self._data["users"]

    @callback
    def async_get_login(self, username: str) -> dict[str, str] | None:
        """Return the stored login that a username is checked against."""
        username = self.normalize_username(username)
        found = None

        # The last match, like validate_login.
        for user in self.users:
            if self.normalize_username(user["username"]) == username:
                found = user

        return found

    def validate_login(self, username: str, password: str) -> None:
        """Validate a username and password.

        Raises InvalidAuth if auth invalid.
        """
        username = self.normalize_username(username)
        found = None

        # Compare all users to avoid timing attacks.
        for user in self.users:
            if self.normalize_username(user["username"]) == username:
                found = user

        self.validate_password(found, password)

    def validate_password(self, login: dict[str, str] | None, password: str) -> None:
        """Validate a password against a stored login.

        Raises InvalidAuth if auth invalid.
        """
        dummy = b"$2b$12$CiuFGszHx9eNHxPuQcwBWez4CwDTOcLTX5CbOpV6gef2nYuXkY7BO"

        if login is None:
            # check a hash to make timing the same as if user was found
            bcrypt.checkpw(b"foo", dummy)
            raise InvalidAuth

        user_hash = base64.b64decode(login["password"])

        # bcrypt.checkpw is timing-safe
        # With bcrypt 5.0 passing a password longer than 72 bytes raises a ValueError.
        # Previously the password was silently truncated.
        # https://github.com/pyca/bcrypt/pull/1000
        if not bcrypt.checkpw(password.encode()[:72], user_hash):
            raise InvalidAuth

    def hash_password(self, password: str, for_storage: bool = False) -> bytes:
        """Encode a password."""
        # With bcrypt 5.0 passing a password longer than 72 bytes raises a ValueError.
        # Previously the password was silently truncated.
        # https://github.com/pyca/bcrypt/pull/1000
        hashed: bytes = bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt(rounds=12))

        if for_storage:
            hashed = base64.b64encode(hashed)
        return hashed

    def add_auth(self, username: str, password: str) -> None:
        """Add a new authenticated user/pass.

        Raises InvalidUsername if the new username is invalid.
        """
        # Checked before hashing, so a taken username costs no hash.
        self.validate_new_username(username)
        self.add_hashed_auth(username, self.hash_password(password, True))

    def add_hashed_auth(self, username: str, hashed_password: bytes) -> None:
        """Add a new user with a password hashed for storage.

        Raises InvalidUsername if the new username is invalid.
        """
        self.validate_new_username(username)

        self.users.append({"username": username, "password": hashed_password.decode()})

    @callback
    def async_remove_auth(self, username: str) -> None:
        """Remove authentication."""
        username = self.normalize_username(username)

        index = None
        for i, user in enumerate(self.users):
            if self.normalize_username(user["username"]) == username:
                index = i
                break

        if index is None:
            raise InvalidUser(translation_key="user_not_found")

        self.users.pop(index)

    def change_password(self, username: str, new_password: str) -> None:
        """Update the password.

        Raises InvalidUser if user cannot be found.
        """
        username = self.normalize_username(username)

        for user in self.users:
            if self.normalize_username(user["username"]) == username:
                user["password"] = self.hash_password(new_password, True).decode()
                break
        else:
            raise InvalidUser(translation_key="user_not_found")

    @callback
    def validate_new_username(self, new_username: str) -> None:
        """Validate that username is normalized and unique.

        Raises InvalidUsername if the new username is invalid.
        """
        normalized_username = self.normalize_username(new_username)
        if normalized_username != new_username:
            raise InvalidUsername(
                translation_key="username_not_normalized",
                translation_placeholders={"new_username": new_username},
            )

        if any(
            self.normalize_username(user["username"]) == normalized_username
            for user in self.users
        ):
            raise InvalidUsername(
                translation_key="username_already_exists",
                translation_placeholders={"username": new_username},
            )

    @callback
    def change_username(self, username: str, new_username: str) -> None:
        """Update the username.

        Raises InvalidUser if user cannot be found.
        Raises InvalidUsername if the new username is invalid.
        """
        username = self.normalize_username(username)
        self.validate_new_username(new_username)

        for user in self.users:
            if self.normalize_username(user["username"]) == username:
                user["username"] = new_username
                assert self._data is not None
                break
        else:
            raise InvalidUser(translation_key="user_not_found")

    async def async_save(self) -> None:
        """Save data."""
        if self._data is not None:
            await self._store.async_save(self._data)


@AUTH_PROVIDERS.register("homeassistant")
class HassAuthProvider(AuthProvider):
    """Auth provider based on a local storage of users in Home Assistant config dir."""

    DEFAULT_TITLE = "Home Assistant Local"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize an Home Assistant auth provider."""
        super().__init__(*args, **kwargs)
        self.data: Data | None = None
        self._init_lock = asyncio.Lock()
        # Held while a login is added, changed, renamed or removed, so the
        # rollback of a failed create can't undo another change. Not held when
        # credentials are removed, as that rollback removes them itself.
        self.change_lock = asyncio.Lock()

    @override
    async def async_initialize(self) -> None:
        """Initialize the auth provider."""
        async with self._init_lock:
            if self.data is not None:
                return

            data = Data(self.hass)
            await data.async_load()
            self.data = data

    @override
    async def async_login_flow(self, context: AuthFlowContext | None) -> HassLoginFlow:
        """Return a flow to login."""
        return HassLoginFlow(self)

    @override
    async def async_verify_step_up(
        self, user: User, data: Mapping[str, Any], context: AuthFlowContext | None
    ) -> None:
        """Verify the current password of an already signed in user."""
        if (username := self.async_get_username(user)) is None:
            raise InvalidStepUpError("User has no credentials for this provider.")

        # An empty password is valid when it is the one that is stored.
        if not isinstance(password := data.get("password"), str):
            raise InvalidStepUpError("No password provided.")

        try:
            await self.async_validate_login(username, password)
        except InvalidAuth as err:
            raise InvalidStepUpError("Invalid password.") from err

    @callback
    def async_get_username(self, user: User) -> str | None:
        """Return the username the user is known by with this provider."""
        for credential in user.credentials:
            if (
                credential.auth_provider_type == self.type
                and credential.auth_provider_id == self.id
            ):
                return str(credential.data["username"])

        return None

    async def async_validate_login(self, username: str, password: str) -> None:
        """Validate a username and password."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        login = self.data.async_get_login(username)
        stored = None if login is None else dict(login)

        await self.hass.async_add_executor_job(
            self.data.validate_password, stored, password
        )

        # The password was checked against the stored entry as it was before the
        # executor job. If there was none, or it changed meanwhile, the check is
        # stale.
        current = self.data.async_get_login(username)
        if login is None or current is not login or current != stored:
            raise InvalidAuth

    async def async_add_auth(self, username: str, password: str) -> None:
        """Call add_auth on data."""
        async with self.change_lock:
            # Checked before hashing, so a taken username costs no hash.
            await self.async_validate_new_username(username)
            await self.async_add_hashed_auth(
                username, await self.async_hash_password(password)
            )

    async def async_hash_password(self, password: str) -> bytes:
        """Hash a password for storage, without adding it to anything."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        return await self.hass.async_add_executor_job(
            self.data.hash_password, password, True
        )

    async def async_validate_new_username(self, username: str) -> None:
        """Raise InvalidUsername if the username can't be added."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        self.data.validate_new_username(username)

    async def async_add_hashed_auth(
        self, username: str, hashed_password: bytes
    ) -> None:
        """Add a username with a password from async_hash_password.

        Needs the change lock.
        """
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        self.data.add_hashed_auth(username, hashed_password)
        self._async_revoke_new_credentials(username)
        try:
            await self.data.async_save()
        # Also when cancelled, so the password isn't left in memory either.
        except BaseException:
            # Removing its user may have removed it already.
            with suppress(InvalidUser):
                self.data.async_remove_auth(username)
            self._async_revoke_new_credentials(username)
            # An earlier save may have stored it already.
            with suppress(Exception):
                await self.data.async_save()
            raise

    async def async_remove_auth(self, username: str) -> None:
        """Call remove_auth on data."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        self.data.async_remove_auth(username)
        self._async_revoke_new_credentials(username)
        await self.data.async_save()

    async def async_change_password(self, username: str, new_password: str) -> None:
        """Call change_password on data."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        login = self.data.async_get_login(username)
        async with self.change_lock:
            # The username may have been given to another user while waiting.
            if self.data.async_get_login(username) is not login:
                raise InvalidUser(translation_key="user_not_found")
            await self.async_change_password_locked(username, new_password)

    async def async_change_password_locked(
        self, username: str, new_password: str
    ) -> None:
        """Change the password of a username looked up under the change lock.

        Needs the change lock.
        """
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        await self.hass.async_add_executor_job(
            self.data.change_password, username, new_password
        )
        self._async_revoke_new_credentials(username)
        await self.data.async_save()

    async def async_change_username(
        self, credential: Credentials, new_username: str
    ) -> None:
        """Validate new username and change it including updating credentials object."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        self.data.change_username(credential.data["username"], new_username)
        # The store only revokes for the exact stored data, which may hold a
        # username that is not normalized.
        self._async_revoke_new_credentials(credential.data["username"])
        self._async_revoke_new_credentials(new_username)
        self.hass.auth.async_update_user_credentials_data(
            credential, {**credential.data, "username": new_username}
        )
        await self.data.async_save()

    @override
    async def async_get_or_create_credentials(
        self, flow_result: Mapping[str, str]
    ) -> Credentials:
        """Get credentials based on the flow result."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        norm_username = self.data.normalize_username
        username = norm_username(flow_result["username"])

        for credential in await self.async_credentials():
            if norm_username(credential.data["username"]) == username:
                return credential

        # Create new credentials.
        return self.async_create_credentials({"username": username})

    @callback
    def _async_revoke_new_credentials(self, username: str) -> None:
        """Revoke the new credentials issued for a changed login."""
        if self.data is None:
            return

        # New credentials are issued for the normalized username.
        self.store.async_revoke_new_credentials(
            self.type, self.id, {"username": self.data.normalize_username(username)}
        )

    @override
    async def async_user_meta_for_credentials(
        self, credentials: Credentials
    ) -> UserMeta:
        """Get extra info for this credential."""
        return UserMeta(name=credentials.data["username"], is_active=True)

    @override
    async def async_will_remove_credentials(self, credentials: Credentials) -> None:
        """When credentials get removed, also remove the auth."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        self._async_revoke_new_credentials(credentials.data["username"])
        try:
            self.data.async_remove_auth(credentials.data["username"])
            await self.data.async_save()
        except InvalidUser:
            # Can happen if somehow we didn't clean up a credential
            pass


class HassLoginFlow(MfaLoginFlow[HassAuthProvider]):
    """Handler for the login flow."""

    @override
    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> AuthFlowResult:
        """Handle the step of the form."""
        errors = {}

        if user_input is not None:
            try:
                await self._auth_provider.async_validate_login(
                    user_input["username"], user_input["password"]
                )
            except InvalidAuth:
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
