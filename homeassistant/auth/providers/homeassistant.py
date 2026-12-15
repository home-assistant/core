"""Home Assistant auth provider."""

import asyncio
import base64
from collections.abc import Mapping
from contextlib import suppress
from typing import Any, cast, override

import bcrypt
import probatio

from homeassistant.const import CONF_ID
from homeassistant.core import HomeAssistant, callback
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
            hass, STORAGE_VERSION, STORAGE_KEY, private=True, atomic_writes=True
        )
        self._data: dict[str, list[dict[str, str]]] | None = None
        # Usernames whose password isn't saved yet and may be removed again.
        self._unsaved: set[str] = set()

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

    def validate_login(self, username: str, password: str) -> None:
        """Validate a username and password.

        Raises InvalidAuth if auth invalid.
        """
        username = self.normalize_username(username)
        dummy = b"$2b$12$CiuFGszHx9eNHxPuQcwBWez4CwDTOcLTX5CbOpV6gef2nYuXkY7BO"
        found = None

        # Compare all users to avoid timing attacks.
        for user in self.users:
            if self.normalize_username(user["username"]) == username:
                found = user

        if found is None or username in self._unsaved:
            # check a hash to make timing the same as if user was found
            bcrypt.checkpw(b"foo", dummy)
            raise InvalidAuth

        user_hash = base64.b64decode(found["password"])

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
        self.add_hashed_auth(username, self.hash_password(password, True))

    def add_hashed_auth(
        self, username: str, hashed_password: bytes, *, saved: bool = True
    ) -> None:
        """Add a new user with a password hashed for storage.

        A password that isn't saved can't log in until async_mark_saved.
        Raises InvalidUsername if the new username is invalid.
        """
        self.validate_new_username(username)

        if not saved:
            self._unsaved.add(username)
        self.users.append({"username": username, "password": hashed_password.decode()})

    @callback
    def async_mark_saved(self, username: str) -> None:
        """Let a password added without being saved log in."""
        self._unsaved.discard(username)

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
        self._unsaved.discard(username)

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
        # Unknown until saved, as its removal on a failed save goes by username.
        if username in self._unsaved:
            raise InvalidUser(translation_key="user_not_found")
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

    @callback
    def async_delay_save(self) -> None:
        """Save data after the writes already running."""
        if (data := self._data) is not None:
            self._store.async_delay_save(lambda: data)


@AUTH_PROVIDERS.register("homeassistant")
class HassAuthProvider(AuthProvider):
    """Auth provider based on a local storage of users in Home Assistant config dir."""

    DEFAULT_TITLE = "Home Assistant Local"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Initialize an Home Assistant auth provider."""
        super().__init__(*args, **kwargs)
        self.data: Data | None = None
        self._init_lock = asyncio.Lock()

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

        await self.hass.async_add_executor_job(
            self.data.validate_login, username, password
        )

    async def async_add_auth(self, username: str, password: str) -> None:
        """Call add_auth on data."""
        # Hashed first, so the username is checked and added in one go and two
        # requests for the same username can't both add it.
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

    @callback
    def async_validate_new_username(self, username: str) -> None:
        """Raise InvalidUsername if the username can't be added."""
        assert self.data is not None
        self.data.validate_new_username(username)

    async def async_add_hashed_auth(
        self, username: str, hashed_password: bytes
    ) -> None:
        """Add a username with a password from async_hash_password."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        # A login checking it before it is saved could outlive its removal.
        self.data.add_hashed_auth(username, hashed_password, saved=False)
        # Cancelling can't stop a write that already runs, so it keeps the store
        # until it is done and the removal below is saved after it.
        save = self.hass.async_create_task(self.data.async_save())
        try:
            await asyncio.shield(save)
        except BaseException:
            # Not kept either, so removing it again doesn't depend on saving.
            # Removing its user may have removed it already.
            with suppress(InvalidUser):
                self.data.async_remove_auth(username)
            # The write may have finished before a cancellation, so save the removal.
            self.data.async_delay_save()
            raise
        self.data.async_mark_saved(username)

    async def async_remove_auth(self, username: str) -> None:
        """Call remove_auth on data."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        self.data.async_remove_auth(username)
        await self.data.async_save()

    async def async_change_password(self, username: str, new_password: str) -> None:
        """Call change_password on data."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        await self.hass.async_add_executor_job(
            self.data.change_password, username, new_password
        )
        await self.data.async_save()

    async def async_change_username(
        self, credential: Credentials, new_username: str
    ) -> None:
        """Validate new username and change it including updating credentials object."""
        if self.data is None:
            await self.async_initialize()
            assert self.data is not None

        self.data.change_username(credential.data["username"], new_username)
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
