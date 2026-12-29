"""Support for (EMEA/EU-based) Honeywell TCC systems."""

from collections.abc import Mapping
from datetime import timedelta
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, override

from evohomeasync.auth import (
    SZ_SESSION_ID,
    SZ_SESSION_ID_EXPIRES,
    AbstractSessionManager,
)
from evohomeasync.schemas import TccFailureCode
from evohomeasync2.auth import CREDS_USER_PASSWORD, AbstractTokenManager
from evohomeasync2.schemas.const import OAUTH_GRANT_TYPE, TccOAuthError

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN, STORAGE_VER

if TYPE_CHECKING:
    from .coordinator import EvoConfigEntry


class _TokenStoreT(TypedDict):
    username: str
    refresh_token: str
    access_token: str
    access_token_expires: str  # dt.isoformat()  # TZ-aware
    session_id: NotRequired[str]
    session_id_expires: NotRequired[str]  # dt.isoformat()  # TZ-aware


# The tokens of a config flow's login (by user id), until the entry's setup saves them
_FLOW_TOKENS: HassKey[dict[str, _TokenStoreT]] = HassKey(f"{DOMAIN}_flow_tokens")


def token_store(hass: HomeAssistant, entry: EvoConfigEntry) -> Store[_TokenStoreT]:
    """Return the store of the cached tokens of a config entry.

    The key is the user id of the account (the config entry's unique id).
    """
    return Store(
        hass, STORAGE_VER, f"{DOMAIN}.{entry.unique_id}", private=True, owner=entry
    )


@callback
def async_hand_over_tokens(
    hass: HomeAssistant, user_id: str, token_manager: TokenManager
) -> None:
    """Keep the tokens of a config flow's login for the setup of its entry.

    The vendor limits the rate of logins, so the setup must not have to log in again.
    """
    hass.data.setdefault(_FLOW_TOKENS, {})[user_id] = token_manager.export_cache()


async def async_save_flow_tokens(
    hass: HomeAssistant, entry: EvoConfigEntry, store: Store[_TokenStoreT]
) -> None:
    """Save the tokens a config flow handed over for the entry, if any."""
    if TYPE_CHECKING:
        assert entry.unique_id is not None
    if tokens := hass.data.get(_FLOW_TOKENS, {}).pop(entry.unique_id, None):
        await store.async_save(tokens)


class TokenManager(AbstractTokenManager, AbstractSessionManager):
    """A token manager that uses a cache file to store the tokens."""

    def __init__(
        self,
        *args: Any,
        store: Store[_TokenStoreT] | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialise the token manager.

        Without a store, the cache isn't used: the credentials are always used to log in
        (as a config flow must check them), and the new tokens aren't saved.
        """
        super().__init__(*args, **kwargs)

        self._store = store
        self._cache_loaded = False

    @override
    def _is_bad_credentials(self, data: Mapping[str, str], code: str | None) -> bool:
        """Return True if a failed request (v1 or v2) was refused for the credentials.

        Without this, only the v2 check would apply (it is first in the MRO).
        """

        if (
            code == TccOAuthError.INVALID_GRANT
            and data.get(OAUTH_GRANT_TYPE) == CREDS_USER_PASSWORD[OAUTH_GRANT_TYPE]
        ):
            return True
        return code == TccFailureCode.EMAIL_OR_PASSWORD_INCORRECT

    @override
    async def get_access_token(self) -> str:
        """Return a valid access token.

        If the cached entry is not valid, will fetch a new access token.
        """

        if self._store is not None and not self._cache_loaded:
            await self._load_cache_from_store(self._store)

        return await super().get_access_token()

    @override
    async def get_session_id(self) -> str:
        """Return a valid session id.

        If the cached entry is not valid, will fetch a new session id.
        """

        if self._store is not None and not self._cache_loaded:
            await self._load_cache_from_store(self._store)

        return await super().get_session_id()

    async def _load_cache_from_store(self, store: Store[_TokenStoreT]) -> None:
        """Load the user entry from the cache.

        Assumes single reader/writer. Reads only once, at initialization.
        """

        cache = await store.async_load()
        self._cache_loaded = True

        if not cache or cache["username"] != self.client_id:
            return

        if SZ_SESSION_ID in cache:
            # older caches may not have stored when the session id expires
            session_id_expires = cache.get(SZ_SESSION_ID_EXPIRES) or (
                (dt_util.utcnow() + timedelta(minutes=15)).isoformat()
            )
            self.import_session_id(
                {
                    SZ_SESSION_ID: cache[SZ_SESSION_ID],
                    SZ_SESSION_ID_EXPIRES: session_id_expires,
                }
            )
        self.import_access_token(cache)

    @override
    async def save_access_token(self) -> None:  # an abstractmethod
        """Save the access token (and expiry dtm, refresh token) to the cache."""
        if self._store is not None:
            await self._store.async_save(self.export_cache())

    @override
    async def save_session_id(self) -> None:  # an abstractmethod
        """Save the session id (and expiry dtm) to the cache."""
        if self._store is not None:
            await self._store.async_save(self.export_cache())

    def export_cache(self) -> _TokenStoreT:
        """Return the access token (and session id, if any) as cached in the store."""

        cache: _TokenStoreT = {
            "username": self.client_id,
            **self.export_access_token(),
        }
        if self.session_id:
            cache.update(self.export_session_id())

        return cache
