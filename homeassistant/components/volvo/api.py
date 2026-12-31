"""API for Volvo bound to Home Assistant OAuth."""

from dataclasses import dataclass
from datetime import timedelta
from http import HTTPStatus
import logging
import time
from typing import cast, override

from aiohttp import ClientSession, RequestInfo
from multidict import MultiMapping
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

# Volvo sometimes rejects a valid refresh token with 403 Forbidden for a while.
# Retry with a doubling delay, scheduled from the first 403 so a late retry
# doesn't push back the next ones, and only ask for reauthentication when the
# next retry would fall outside the grace period.
TOKEN_REFRESH_FORBIDDEN_FIRST_RETRY = timedelta(minutes=2)
TOKEN_REFRESH_FORBIDDEN_GRACE = timedelta(minutes=65)

_LOGGER = logging.getLogger(__name__)
_TO_REDACT = ["access_token", "id_token", "refresh_token"]


@dataclass
class ForbiddenRefresh:
    """A refresh token Volvo keeps rejecting with 403 Forbidden."""

    refresh_token: str
    first_forbidden: float
    next_attempt: float
    retry_delay: float
    request_info: RequestInfo
    headers: MultiMapping[str] | None
    message: str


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
        self._forbidden = hass.data.setdefault(DATA_REFRESH_FORBIDDEN, {})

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
        """Refresh a token, retrying a 403 with backoff before asking to reauth."""
        refresh_token = token["refresh_token"]
        forbidden = self._forbidden.get(self._entry_id)
        now = time.monotonic()

        if forbidden is not None and forbidden.refresh_token != refresh_token:
            forbidden = None

        if forbidden is not None and now < forbidden.next_attempt:
            raise self._transient_error(forbidden, forbidden.next_attempt - now)

        try:
            new_token = await self._implementation.async_refresh_token(token)
        except OAuth2TokenRequestReauthError as err:
            if err.status != HTTPStatus.FORBIDDEN:
                raise

            now = time.monotonic()

            if forbidden is None:
                forbidden = ForbiddenRefresh(
                    refresh_token=refresh_token,
                    first_forbidden=now,
                    next_attempt=now,
                    retry_delay=TOKEN_REFRESH_FORBIDDEN_FIRST_RETRY.total_seconds(),
                    request_info=err.request_info,
                    headers=err.headers,
                    message=err.message,
                )
                self._forbidden[self._entry_id] = forbidden
            else:
                forbidden.retry_delay *= 2

            next_attempt = forbidden.next_attempt + forbidden.retry_delay

            # Skip retries that were missed, e.g. while the entry was not loaded
            while next_attempt <= now:
                forbidden.retry_delay *= 2
                next_attempt += forbidden.retry_delay

            if (
                next_attempt - forbidden.first_forbidden
                > TOKEN_REFRESH_FORBIDDEN_GRACE.total_seconds()
            ):
                raise

            forbidden.next_attempt = next_attempt
            retry_after = next_attempt - now
            _LOGGER.debug(
                "Token refresh forbidden, retrying in %.0f seconds", retry_after
            )
            raise self._transient_error(forbidden, retry_after) from err

        self._forbidden.pop(self._entry_id, None)
        _LOGGER.debug("Token refreshed: %s", async_redact_data(new_token, _TO_REDACT))

        return new_token

    def _transient_error(
        self, forbidden: ForbiddenRefresh, retry_after: float
    ) -> OAuth2TokenRequestTransientError:
        # pylint: disable-next=home-assistant-exception-not-translated
        transient = OAuth2TokenRequestTransientError(
            request_info=forbidden.request_info,
            status=HTTPStatus.FORBIDDEN,
            message=forbidden.message,
            headers=forbidden.headers,
            domain=self.service_domain,
        )
        # Keeps setup retries in line with the backoff
        transient.retry_after = retry_after
        return transient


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
