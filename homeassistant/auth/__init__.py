"""Provide an authentication layer for Home Assistant."""

import asyncio
from collections import OrderedDict
from collections.abc import Mapping
from datetime import datetime, timedelta
from functools import partial
from ipaddress import IPv4Address, IPv6Network
import logging
import time
from typing import Any, cast, override

import jwt

from homeassistant.core import (
    CALLBACK_TYPE,
    HassJob,
    HassJobType,
    HomeAssistant,
    callback,
)
from homeassistant.data_entry_flow import (
    FlowHandler,
    FlowManager,
    FlowResultType,
    UnknownHandler,
)
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from . import auth_store, jwt_wrapper, models
from .const import (
    ACCESS_TOKEN_EXPIRATION,
    GROUP_ID_ADMIN,
    LOGIN_FLOW_EVICTION_INTERVAL,
    LOGIN_FLOW_EXPIRATION,
    MAX_LOGIN_FLOWS,
    MAX_LOGIN_FLOWS_PER_SOURCE,
    MFA_SESSION_EXPIRATION,
    REFRESH_TOKEN_EXPIRATION,
)
from .mfa_modules import MultiFactorAuthModule, auth_mfa_module_from_config
from .models import AuthFlowContext, AuthFlowResult
from .providers import AuthProvider, LoginFlow, MfaLoginFlow, auth_provider_from_config

_LOGGER = logging.getLogger(__name__)

EVENT_USER_ADDED = "user_added"
EVENT_USER_UPDATED = "user_updated"
EVENT_USER_REMOVED = "user_removed"

type _MfaModuleDict = dict[str, MultiFactorAuthModule]
type _ProviderKey = tuple[str, str | None]
type _ProviderDict = dict[_ProviderKey, AuthProvider]


class InvalidAuthError(Exception):
    """Raised when a authentication error occurs."""


class InvalidProvider(Exception):
    """Authentication provider not found."""


class DuplicateCredentialsError(Exception):
    """Raised when new credentials match credentials stored in the meantime."""


class TooManyRequestsError(Exception):
    """Raised when too many login flows are in progress."""


async def auth_manager_from_config(
    hass: HomeAssistant,
    provider_configs: list[dict[str, Any]],
    module_configs: list[dict[str, Any]],
) -> AuthManager:
    """Initialize an auth manager from config.

    CORE_CONFIG_SCHEMA will make sure no duplicated auth providers or
    mfa modules exist in configs.
    """
    store = auth_store.AuthStore(hass)
    await store.async_load()
    if provider_configs:
        providers = await asyncio.gather(
            *(
                auth_provider_from_config(hass, store, config)
                for config in provider_configs
            )
        )
    else:
        providers = []
    # So returned auth providers are in same order as config
    provider_hash: _ProviderDict = OrderedDict()
    for provider in providers:
        key = (provider.type, provider.id)
        provider_hash[key] = provider

    # A broken provider must not take every other way into the instance with it.
    results = await asyncio.gather(
        *(provider.async_initialize() for provider in providers),
        return_exceptions=True,
    )
    for provider, result in zip(providers, results, strict=True):
        if isinstance(result, Exception):
            _LOGGER.error(
                "Error initializing auth provider %s: %s",
                provider.type,
                result,
                exc_info=result,
            )
        elif isinstance(result, BaseException):
            raise result

    if module_configs:
        modules = await asyncio.gather(
            *(auth_mfa_module_from_config(hass, config) for config in module_configs)
        )
    else:
        modules = []
    # So returned auth modules are in same order as config
    module_hash: _MfaModuleDict = OrderedDict()
    for module in modules:
        module_hash[module.id] = module

    manager = AuthManager(hass, store, provider_hash, module_hash)
    await manager.async_setup()
    return manager


@callback
def _async_login_flow_source(
    context: AuthFlowContext | None,
) -> IPv4Address | IPv6Network | None:
    """Return the source a login flow counts toward.

    IPv6 addresses are grouped by their /64 network, which a client usually has
    all of to pick addresses from.
    """
    if context is None or (address := context.get("ip_address")) is None:
        return None
    if isinstance(address, IPv4Address):
        return address
    if (mapped := address.ipv4_mapped) is not None:
        return mapped
    return IPv6Network((address, 64), strict=False)


@callback
def _async_login_flow_evictable(flow: FlowHandler[Any, Any, Any]) -> bool:
    """Return if a login flow may be evicted to make room for a new one.

    Flows waiting for MFA passed a password check, so a flood can't create them.
    """
    return not isinstance(flow, MfaLoginFlow) or flow.user is None


@callback
def _async_login_flow_expired(flow: LoginFlow[Any], now: float) -> bool:
    """Return if a login flow is too old to continue."""
    # A flow waiting for MFA can't finish after the shorter MFA window.
    expiration = (
        MFA_SESSION_EXPIRATION
        if isinstance(flow, MfaLoginFlow) and flow.user is not None
        else LOGIN_FLOW_EXPIRATION
    )
    return now - flow.created_at > expiration.total_seconds()


class AuthManagerFlowManager(
    FlowManager[AuthFlowContext, AuthFlowResult, tuple[str, str]]
):
    """Manage authentication flows."""

    _flow_result = AuthFlowResult

    def __init__(self, hass: HomeAssistant, auth_manager: AuthManager) -> None:
        """Init auth manager flows."""
        super().__init__(hass)
        self.auth_manager = auth_manager
        self._next_eviction = 0.0

    @override
    async def async_create_flow(
        self,
        handler_key: tuple[str, str],
        *,
        context: AuthFlowContext | None = None,
        data: dict[str, Any] | None = None,
    ) -> LoginFlow[Any]:
        """Create a login flow."""
        auth_provider = self.auth_manager.get_auth_provider(*handler_key)
        # Not offered on the login screen is answered like not configured, so
        # it doesn't reveal which providers are set up.
        if not auth_provider or not auth_provider.async_can_start_login(
            context or AuthFlowContext()
        ):
            raise UnknownHandler
        now = time.monotonic()
        for flow in list(self._progress.values()):
            if _async_login_flow_expired(cast(LoginFlow, flow), now):
                self.async_abort(flow.flow_id)

        source = _async_login_flow_source(context)
        source_flows = [
            flow
            for flow in self._progress.values()
            if _async_login_flow_source(flow.context) == source
        ]
        if len(source_flows) >= MAX_LOGIN_FLOWS_PER_SOURCE:
            # A source at its limit only pushes out its own oldest flow, so a
            # flood from one place can't take away anybody else's login.
            evictable = next(filter(_async_login_flow_evictable, source_flows), None)
            if evictable is None:
                raise TooManyRequestsError
            self.async_abort(evictable.flow_id)
        elif len(self._progress) >= MAX_LOGIN_FLOWS:
            # Only a flood from many sources gets here. Evicting at most one
            # flow per interval, from the source with the most, lets new logins
            # in without pushing out the ones in progress.
            flows_by_source: dict[
                IPv4Address | IPv6Network | None, list[FlowHandler[Any, Any, Any]]
            ] = {}
            for flow in self._progress.values():
                flows_by_source.setdefault(
                    _async_login_flow_source(flow.context), []
                ).append(flow)
            # Flows waiting for MFA count toward their source but stay.
            evictable = next(
                (
                    flow
                    for flows in sorted(flows_by_source.values(), key=len, reverse=True)
                    for flow in flows
                    if _async_login_flow_evictable(flow)
                ),
                None,
            )
            if evictable is None or now < self._next_eviction:
                raise TooManyRequestsError
            self._next_eviction = now + LOGIN_FLOW_EVICTION_INTERVAL.total_seconds()
            self.async_abort(evictable.flow_id)
        return await auth_provider.async_login_flow(context)

    @override
    async def async_configure(
        self, flow_id: str, user_input: dict | None = None
    ) -> AuthFlowResult:
        """Continue a login flow unless it has expired."""
        if (flow := self._progress.get(flow_id)) is not None and (
            _async_login_flow_expired(cast(LoginFlow, flow), time.monotonic())
        ):
            self.async_abort(flow_id)
            # Answered like an expired MFA step, so it's no failed login.
            return flow.async_abort(reason="login_expired")
        return await super().async_configure(flow_id, user_input)

    @override
    async def async_finish_flow(
        self,
        flow: FlowHandler[AuthFlowContext, AuthFlowResult, tuple[str, str]],
        result: AuthFlowResult,
    ) -> AuthFlowResult:
        """Return a user as result of login flow.

        This method is called when a flow step returns FlowResultType.ABORT or
        FlowResultType.CREATE_ENTRY.
        """
        if result["type"] is not FlowResultType.CREATE_ENTRY:
            return result

        # we got final result
        if isinstance(result["data"], models.Credentials):
            result["result"] = result["data"]
            return result

        auth_provider = self.auth_manager.get_auth_provider(*result["handler"])
        if not auth_provider:
            raise KeyError(f"Unknown auth provider {result['handler']}")

        result["result"] = await auth_provider.async_get_or_create_credentials(
            cast(Mapping[str, str], result["data"]),
        )
        return result


class AuthManager:
    """Manage the authentication for Home Assistant."""

    def __init__(
        self,
        hass: HomeAssistant,
        store: auth_store.AuthStore,
        providers: _ProviderDict,
        mfa_modules: _MfaModuleDict,
    ) -> None:
        """Initialize the auth manager."""
        self.hass = hass
        self._store = store
        self._providers = providers
        self._mfa_modules = mfa_modules
        self.login_flow = AuthManagerFlowManager(hass, self)
        self._revoke_callbacks: dict[str, set[CALLBACK_TYPE]] = {}
        self._create_user_lock = asyncio.Lock()
        self._expire_callback: CALLBACK_TYPE | None = None
        self._remove_expired_job = HassJob(
            self._async_remove_expired_refresh_tokens, job_type=HassJobType.Callback
        )

    async def async_setup(self) -> None:
        """Set up the auth manager."""
        hass = self.hass
        hass.async_add_shutdown_job(
            HassJob(
                self._async_cancel_expiration_schedule, job_type=HassJobType.Callback
            )
        )
        self._async_track_next_refresh_token_expiration()

    @property
    def auth_providers(self) -> list[AuthProvider]:
        """Return a list of available auth providers."""
        return list(self._providers.values())

    @property
    def auth_mfa_modules(self) -> list[MultiFactorAuthModule]:
        """Return a list of available auth modules."""
        return list(self._mfa_modules.values())

    def get_auth_provider(
        self, provider_type: str, provider_id: str | None
    ) -> AuthProvider | None:
        """Return an auth provider, None if not found."""
        return self._providers.get((provider_type, provider_id))

    def get_auth_providers(self, provider_type: str) -> list[AuthProvider]:
        """Return a List of auth provider of one type, Empty if not found."""
        return [
            provider
            for (p_type, _), provider in self._providers.items()
            if p_type == provider_type
        ]

    def get_auth_mfa_module(self, module_id: str) -> MultiFactorAuthModule | None:
        """Return a multi-factor auth module, None if not found."""
        return self._mfa_modules.get(module_id)

    async def async_get_users(self) -> list[models.User]:
        """Retrieve all users."""
        return await self._store.async_get_users()

    async def async_get_user(self, user_id: str) -> models.User | None:
        """Retrieve a user."""
        return await self._store.async_get_user(user_id)

    async def async_get_owner(self) -> models.User | None:
        """Retrieve the owner."""
        users = await self.async_get_users()
        return next((user for user in users if user.is_owner), None)

    async def async_get_group(self, group_id: str) -> models.Group | None:
        """Retrieve all groups."""
        return await self._store.async_get_group(group_id)

    async def async_get_user_by_credentials(
        self, credentials: models.Credentials
    ) -> models.User | None:
        """Get a user by credential, return None if not found."""
        for user in await self.async_get_users():
            for creds in user.credentials:
                if creds.id == credentials.id:
                    return user

        return None

    async def async_create_system_user(
        self,
        name: str,
        *,
        group_ids: list[str] | None = None,
        local_only: bool | None = None,
    ) -> models.User:
        """Create a system user."""
        user = await self._store.async_create_user(
            name=name,
            system_generated=True,
            is_active=True,
            group_ids=group_ids or [],
            local_only=local_only,
        )

        self.hass.bus.async_fire(EVENT_USER_ADDED, {"user_id": user.id})

        return user

    async def async_create_user(
        self,
        name: str,
        *,
        group_ids: list[str] | None = None,
        local_only: bool | None = None,
    ) -> models.User:
        """Create a user."""
        kwargs: dict[str, Any] = {
            "name": name,
            "is_active": True,
            "group_ids": group_ids or [],
            "local_only": local_only,
        }

        if await self._user_should_be_owner():
            kwargs["is_owner"] = True

        user = await self._store.async_create_user(**kwargs)

        self.hass.bus.async_fire(EVENT_USER_ADDED, {"user_id": user.id})

        return user

    async def async_get_or_create_user(
        self, credentials: models.Credentials
    ) -> models.User:
        """Get or create a user."""
        async with self._create_user_lock:
            if not credentials.is_new:
                user = await self.async_get_user_by_credentials(credentials)
                if user is None:
                    raise ValueError("Unable to find the user.")
                return user

            auth_provider = self._async_get_auth_provider(credentials)

            if auth_provider is None:
                raise RuntimeError("Credential with unknown provider encountered")

            # Each sign in finished before the first code was redeemed brings its
            # own new credentials for the same account.
            if any(
                stored.data == credentials.data
                for stored in await auth_provider.async_credentials()
            ):
                raise DuplicateCredentialsError

            info = await auth_provider.async_user_meta_for_credentials(credentials)

            user = await self._store.async_create_user(
                credentials=credentials,
                name=info.name,
                is_active=info.is_active,
                group_ids=[GROUP_ID_ADMIN if info.group is None else info.group],
                local_only=info.local_only,
            )

        self.hass.bus.async_fire(EVENT_USER_ADDED, {"user_id": user.id})

        return user

    async def async_link_user(
        self, user: models.User, credentials: models.Credentials
    ) -> None:
        """Link credentials to an existing user."""
        linked_user = await self.async_get_user_by_credentials(credentials)
        if linked_user == user:
            return
        if linked_user is not None:
            raise ValueError("Credential is already linked to a user")

        await self._store.async_link_user(user, credentials)

    async def async_remove_user(self, user: models.User) -> None:
        """Remove a user."""
        if user.is_owner:
            raise ValueError("Unable to remove the owner")
        tasks = [
            self.async_remove_credentials(credentials)
            for credentials in user.credentials
        ]

        if tasks:
            await asyncio.gather(*tasks)

        # Revoking runs the callbacks, which close connections using the tokens.
        for refresh_token in list(user.refresh_tokens.values()):
            self.async_remove_refresh_token(refresh_token)

        await self._store.async_remove_user(user)

        self.hass.bus.async_fire(EVENT_USER_REMOVED, {"user_id": user.id})

    async def async_update_user(
        self,
        user: models.User,
        name: str | None = None,
        is_active: bool | None = None,
        group_ids: list[str] | None = None,
        local_only: bool | None = None,
    ) -> None:
        """Update a user."""
        kwargs: dict[str, Any] = {
            attr_name: value
            for attr_name, value in (
                ("name", name),
                ("group_ids", group_ids),
                ("local_only", local_only),
            )
            if value is not None
        }
        await self._store.async_update_user(user, **kwargs)

        if is_active is not None:
            if is_active is True:
                await self.async_activate_user(user)
            else:
                await self.async_deactivate_user(user)

        self.hass.bus.async_fire(EVENT_USER_UPDATED, {"user_id": user.id})

    @callback
    def async_update_user_credentials_data(
        self, credentials: models.Credentials, data: dict[str, Any]
    ) -> None:
        """Update credentials data."""
        self._store.async_update_user_credentials_data(credentials, data=data)

    async def async_activate_user(self, user: models.User) -> None:
        """Activate a user."""
        await self._store.async_activate_user(user)

    async def async_deactivate_user(self, user: models.User) -> None:
        """Deactivate a user."""
        if user.is_owner:
            raise ValueError("Unable to deactivate the owner")
        await self._store.async_deactivate_user(user)
        for refresh_token in list(user.refresh_tokens.values()):
            self.async_remove_refresh_token(refresh_token)

    async def async_remove_credentials(self, credentials: models.Credentials) -> None:
        """Remove credentials and end the sessions that signed in with them."""
        if (provider := self._async_get_auth_provider(credentials)) is not None:
            await provider.async_will_remove_credentials(credentials)

        user = await self.async_get_user_by_credentials(credentials)
        await self._store.async_remove_credentials(credentials)

        if user is None:
            return
        for refresh_token in list(user.refresh_tokens.values()):
            if (
                refresh_token.credential is not None
                and refresh_token.credential.id == credentials.id
            ):
                self.async_remove_refresh_token(refresh_token)

    async def async_enable_user_mfa(
        self, user: models.User, mfa_module_id: str, data: Any
    ) -> None:
        """Enable a multi-factor auth module for user."""
        if user.system_generated:
            raise ValueError(
                "System generated users cannot enable multi-factor auth module."
            )

        if (module := self.get_auth_mfa_module(mfa_module_id)) is None:
            raise ValueError(f"Unable find multi-factor auth module: {mfa_module_id}")

        await module.async_setup_user(user.id, data)

    async def async_disable_user_mfa(
        self, user: models.User, mfa_module_id: str
    ) -> None:
        """Disable a multi-factor auth module for user."""
        if user.system_generated:
            raise ValueError(
                "System generated users cannot disable multi-factor auth module."
            )

        if (module := self.get_auth_mfa_module(mfa_module_id)) is None:
            raise ValueError(f"Unable find multi-factor auth module: {mfa_module_id}")

        await module.async_depose_user(user.id)

    async def async_get_enabled_mfa(self, user: models.User) -> dict[str, str]:
        """List enabled mfa modules for user."""
        modules: dict[str, str] = OrderedDict()
        for module_id, module in self._mfa_modules.items():
            if await module.async_is_user_setup(user.id):
                modules[module_id] = module.name
        return modules

    async def async_create_refresh_token(
        self,
        user: models.User,
        client_id: str | None = None,
        client_name: str | None = None,
        client_icon: str | None = None,
        token_type: str | None = None,
        access_token_expiration: timedelta = ACCESS_TOKEN_EXPIRATION,
        credential: models.Credentials | None = None,
    ) -> models.RefreshToken:
        """Create a new refresh token for a user."""
        if not user.is_active:
            raise ValueError("User is not active")

        if user.system_generated and client_id is not None:
            raise ValueError(
                "System generated users cannot have refresh tokens connected "
                "to a client."
            )

        if token_type is None:
            if user.system_generated:
                token_type = models.TOKEN_TYPE_SYSTEM
            else:
                token_type = models.TOKEN_TYPE_NORMAL

        if token_type is models.TOKEN_TYPE_NORMAL:
            expire_at = time.time() + REFRESH_TOKEN_EXPIRATION
        else:
            expire_at = None

        if user.system_generated != (token_type == models.TOKEN_TYPE_SYSTEM):
            raise ValueError(
                "System generated users can only have system type refresh tokens"
            )

        if token_type == models.TOKEN_TYPE_NORMAL and client_id is None:
            raise ValueError("Client is required to generate a refresh token.")

        if (
            token_type == models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
            and client_name is None
        ):
            raise ValueError("Client_name is required for long-lived access token")

        if token_type == models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN:
            for token in user.refresh_tokens.values():
                if (
                    token.client_name == client_name
                    and token.token_type == models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN
                ):
                    # Each client_name can only have one
                    # long_lived_access_token type of refresh token
                    raise ValueError(f"{client_name} already exists")

        return await self._store.async_create_refresh_token(
            user,
            client_id,
            client_name,
            client_icon,
            token_type,
            access_token_expiration,
            expire_at,
            credential,
        )

    @callback
    def async_get_refresh_token(self, token_id: str) -> models.RefreshToken | None:
        """Get refresh token by id."""
        return self._store.async_get_refresh_token(token_id)

    @callback
    def async_get_refresh_token_by_token(
        self, token: str
    ) -> models.RefreshToken | None:
        """Get refresh token by token."""
        return self._store.async_get_refresh_token_by_token(token)

    @callback
    def async_remove_refresh_token(self, refresh_token: models.RefreshToken) -> None:
        """Delete a refresh token."""
        self._store.async_remove_refresh_token(refresh_token)

        callbacks = self._revoke_callbacks.pop(refresh_token.id, ())
        for revoke_callback in callbacks:
            revoke_callback()

    @callback
    def async_set_expiry(
        self, refresh_token: models.RefreshToken, *, enable_expiry: bool
    ) -> None:
        """Enable or disable expiry of a refresh token."""
        self._store.async_set_expiry(refresh_token, enable_expiry=enable_expiry)

    @callback
    def _async_remove_expired_refresh_tokens(self, _: datetime | None = None) -> None:
        """Remove expired refresh tokens."""
        now = time.time()
        for token in self._store.async_get_refresh_tokens():
            if (expire_at := token.expire_at) is not None and expire_at <= now:
                self.async_remove_refresh_token(token)
        self._async_track_next_refresh_token_expiration()

    @callback
    def _async_track_next_refresh_token_expiration(self) -> None:
        """Initialise all token expiration scheduled tasks."""
        next_expiration = time.time() + REFRESH_TOKEN_EXPIRATION
        for token in self._store.async_get_refresh_tokens():
            if (
                expire_at := token.expire_at
            ) is not None and expire_at < next_expiration:
                next_expiration = expire_at

        self._expire_callback = async_track_point_in_utc_time(
            self.hass,
            self._remove_expired_job,
            dt_util.utc_from_timestamp(next_expiration),
        )

    @callback
    def _async_cancel_expiration_schedule(self) -> None:
        """Cancel tracking of expired refresh tokens."""
        if self._expire_callback:
            self._expire_callback()
            self._expire_callback = None

    @callback
    def _async_unregister(
        self, callbacks: set[CALLBACK_TYPE], callback_: CALLBACK_TYPE
    ) -> None:
        """Unregister a callback."""
        callbacks.remove(callback_)

    @callback
    def async_register_revoke_token_callback(
        self, refresh_token_id: str, revoke_callback: CALLBACK_TYPE
    ) -> CALLBACK_TYPE:
        """Register a callback to be called when the refresh token id is revoked."""
        if refresh_token_id not in self._revoke_callbacks:
            self._revoke_callbacks[refresh_token_id] = set()

        callbacks = self._revoke_callbacks[refresh_token_id]
        callbacks.add(revoke_callback)
        return partial(self._async_unregister, callbacks, revoke_callback)

    @callback
    def async_create_access_token(
        self, refresh_token: models.RefreshToken, remote_ip: str | None = None
    ) -> str:
        """Create a new access token."""
        self.async_validate_refresh_token(refresh_token, remote_ip)

        self._store.async_log_refresh_token_usage(refresh_token, remote_ip)

        now = int(time.time())
        expire_seconds = int(refresh_token.access_token_expiration.total_seconds())
        return jwt.encode(
            {
                "iss": refresh_token.id,
                "iat": now,
                "exp": now + expire_seconds,
            },
            refresh_token.jwt_key,
            algorithm="HS256",
        )

    @callback
    def _async_resolve_provider(
        self, refresh_token: models.RefreshToken
    ) -> AuthProvider | None:
        """Get the auth provider for the given refresh token.

        Raises an exception if the expected provider is no longer available or return
        None if no provider was expected for this refresh token.
        """
        if refresh_token.credential is None:
            return None

        provider = self.get_auth_provider(
            refresh_token.credential.auth_provider_type,
            refresh_token.credential.auth_provider_id,
        )
        if provider is None:
            raise InvalidProvider(
                f"Auth provider {refresh_token.credential.auth_provider_type},"
                f" {refresh_token.credential.auth_provider_id} not available"
            )
        return provider

    @callback
    def async_validate_refresh_token(
        self, refresh_token: models.RefreshToken, remote_ip: str | None = None
    ) -> None:
        """Validate that a refresh token is usable.

        Will raise InvalidAuthError on errors.
        """
        if provider := self._async_resolve_provider(refresh_token):
            provider.async_validate_refresh_token(refresh_token, remote_ip)

    @callback
    def async_validate_access_token(self, token: str) -> models.RefreshToken | None:
        """Return refresh token if an access token is valid."""
        try:
            unverif_claims = jwt_wrapper.unverified_hs256_token_decode(token)
        except jwt.InvalidTokenError:
            return None

        refresh_token = self.async_get_refresh_token(
            cast(str, unverif_claims.get("iss"))
        )

        if refresh_token is None:
            jwt_key = ""
            issuer = ""
        else:
            jwt_key = refresh_token.jwt_key
            issuer = refresh_token.id

        try:
            jwt_wrapper.verify_and_decode(
                token, jwt_key, leeway=10, issuer=issuer, algorithms=["HS256"]
            )
        except jwt.InvalidTokenError, jwt.InvalidKeyError:
            return None

        if refresh_token is None or not refresh_token.user.is_active:
            return None

        return refresh_token

    @callback
    def async_log_access_token_usage(
        self, refresh_token: models.RefreshToken, remote_ip: str | None = None
    ) -> None:
        """Log the usage of a validated access token.

        Only long-lived access tokens are tracked here, other refresh tokens
        log their usage when an access token is created from them.
        """
        if refresh_token.token_type != models.TOKEN_TYPE_LONG_LIVED_ACCESS_TOKEN:
            return
        self._store.async_log_long_lived_access_token_usage(refresh_token, remote_ip)

    @callback
    def _async_get_auth_provider(
        self, credentials: models.Credentials
    ) -> AuthProvider | None:
        """Get auth provider from a set of credentials."""
        auth_provider_key = (
            credentials.auth_provider_type,
            credentials.auth_provider_id,
        )
        return self._providers.get(auth_provider_key)

    async def _user_should_be_owner(self) -> bool:
        """Determine if user should be owner.

        A user should be an owner if it is the first non-system user that is
        being created.
        """
        for user in await self._store.async_get_users():
            if not user.system_generated:
                return False

        return True
