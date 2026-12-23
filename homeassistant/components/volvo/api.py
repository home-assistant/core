"""API for Volvo bound to Home Assistant OAuth."""

from datetime import timedelta
from http import HTTPStatus
import logging
import time
from typing import cast, override

from aiohttp import ClientSession
from volvocarsapi.auth import AccessTokenManager
from volvocarsapi.models import VolvoApiException

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    OAuth2TokenRequestReauthError,
    OAuth2TokenRequestTransientError,
)
from homeassistant.helpers.config_entry_oauth2_flow import (
    AbstractOAuth2BaseImplementation,
    OAuth2Session,
)
from homeassistant.helpers.redact import async_redact_data

from .const import DATA_REFRESH_FORBIDDEN

# Volvo sometimes rejects a valid refresh token with 403 Forbidden for a short
# while. Only ask for reauthentication when it keeps doing so.
TOKEN_REFRESH_FORBIDDEN_GRACE = timedelta(minutes=10)

_LOGGER = logging.getLogger(__name__)
_TO_REDACT = ["access_token", "id_token", "refresh_token"]


class VolvoOAuth2RefreshWrapper(AbstractOAuth2BaseImplementation):
    """Wrap an OAuth2 implementation to retry a forbidden token refresh."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        implementation: AbstractOAuth2BaseImplementation,
    ) -> None:
        """Initialize the wrapper."""
        self._implementation = implementation
        self._entry_id = entry_id
        self._forbidden_since = hass.data.setdefault(DATA_REFRESH_FORBIDDEN, {})

    @property
    @override
    def name(self) -> str:
        """Name of the wrapped implementation."""
        return self._implementation.name

    @property
    @override
    def domain(self) -> str:
        """Domain providing the wrapped implementation."""
        return self._implementation.domain

    @property
    @override
    def service_domain(self) -> str:
        """Domain of the service the tokens are for."""
        return self._implementation.service_domain

    @override
    async def _async_refresh_token(self, token: dict) -> dict:
        """Refresh a token, treating a recent 403 as a transient error."""
        try:
            new_token = await self._implementation.async_refresh_token(token)
        except OAuth2TokenRequestReauthError as err:
            if err.status != HTTPStatus.FORBIDDEN:
                raise

            now = time.time()
            refresh_token = token["refresh_token"]
            forbidden = self._forbidden_since.get(self._entry_id)
            if forbidden is None or forbidden[0] != refresh_token:
                forbidden = (refresh_token, now)
                self._forbidden_since[self._entry_id] = forbidden

            if now - forbidden[1] >= TOKEN_REFRESH_FORBIDDEN_GRACE.total_seconds():
                raise

            _LOGGER.debug("Token refresh forbidden, retrying on the next update")
            # pylint: disable-next=home-assistant-exception-not-translated
            raise OAuth2TokenRequestTransientError(
                request_info=err.request_info,
                history=err.history,
                status=err.status,
                message=err.message,
                headers=err.headers,
                domain=self.service_domain,
            ) from err

        self._forbidden_since.pop(self._entry_id, None)
        _LOGGER.debug("Token refreshed: %s", async_redact_data(new_token, _TO_REDACT))
        return new_token


class VolvoAuth(AccessTokenManager):
    """Provide Volvo authentication tied to an OAuth2 based config entry."""

    def __init__(self, websession: ClientSession, oauth_session: OAuth2Session) -> None:
        """Initialize Volvo auth."""
        super().__init__(websession)
        self._oauth_session = oauth_session

    @override
    async def async_get_access_token(self) -> str:
        """Return a valid access token."""
        try:
            await self._oauth_session.async_ensure_token_valid()
        except OAuth2TokenRequestTransientError as err:
            raise VolvoApiException(
                err.message, "token refresh", status=err.status
            ) from err

        return cast(str, self._oauth_session.token["access_token"])


class ConfigFlowVolvoAuth(AccessTokenManager):
    """Provide Volvo authentication before a ConfigEntry exists.

    This implementation directly provides the token without supporting refresh.
    """

    def __init__(self, websession: ClientSession, token: str) -> None:
        """Initialize ConfigFlowVolvoAuth."""
        super().__init__(websession)
        self._token = token

    @override
    async def async_get_access_token(self) -> str:
        """Return the token for the Volvo API."""
        return self._token
