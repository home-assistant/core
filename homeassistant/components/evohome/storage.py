"""Support for (EMEA/EU-based) Honeywell TCC systems."""

from collections.abc import Mapping
from typing import TYPE_CHECKING, NotRequired, TypedDict, override

from evohomeasync.auth import SZ_SESSION_ID, AbstractSessionManager
from evohomeasync.schemas import TccFailureCode
from evohomeasync2.auth import CREDS_USER_PASSWORD, AbstractTokenManager
from evohomeasync2.schemas.const import OAUTH_GRANT_TYPE, TccOAuthError

from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

if TYPE_CHECKING:
    from .coordinator import EvoConfigEntry


class TokensT(TypedDict):
    """The tokens of an account, as stored in its config entry."""

    refresh_token: str
    access_token: str
    access_token_expires: str  # dt.isoformat()  # TZ-aware
    session_id: NotRequired[str]
    session_id_expires: NotRequired[str]  # dt.isoformat()  # TZ-aware


class TokenManager(AbstractTokenManager, AbstractSessionManager):
    """A token manager that stores the tokens in the config entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        username: str,
        password: str,
        entry: EvoConfigEntry | None = None,
    ) -> None:
        """Initialise the token manager.

        Without an entry, the credentials are always used to log in (as a config flow
        must check them), and the new tokens aren't stored.
        """
        super().__init__(username, password, async_get_clientsession(hass))

        self._hass = hass
        self._entry = entry

        if entry is not None and (tokens := entry.data.get(CONF_TOKEN)):
            self.import_access_token(tokens)
            if SZ_SESSION_ID in tokens:
                self.import_session_id(tokens)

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
    async def save_access_token(self) -> None:  # an abstractmethod
        """Store the access token (and expiry dtm, refresh token)."""
        self._store_tokens()

    @override
    async def save_session_id(self) -> None:  # an abstractmethod
        """Store the session id (and expiry dtm)."""
        self._store_tokens()

    def _store_tokens(self) -> None:
        """Store the tokens in the config entry, if there is one."""
        if self._entry is not None:
            self._hass.config_entries.async_update_entry(
                self._entry,
                data={**self._entry.data, CONF_TOKEN: self.export_tokens()},
            )

    def export_tokens(self) -> TokensT:
        """Return the access token (and session id, if any)."""

        tokens: TokensT = {**self.export_access_token()}
        if self.session_id:
            tokens.update(self.export_session_id())

        return tokens
