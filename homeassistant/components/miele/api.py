"""API for Miele bound to Home Assistant OAuth."""

from typing import cast, override

from aiohttp import ClientSession
from pymiele import MIELE_API, OAUTH2_AUTHORIZE_NEW, OAUTH2_TOKEN_NEW, AbstractAuth

from homeassistant.components.application_credentials import (
    AuthImplementation,
    AuthorizationServer,
    ClientCredential,
)
from homeassistant.helpers import config_entry_oauth2_flow


class DeviceSpecificAuth(AuthImplementation):
    """Use Miele's device-specific provider with personal application credentials."""

    def __init__(self, implementation: AuthImplementation) -> None:
        """Keep the credential identifier and name when changing providers."""
        super().__init__(
            implementation.hass,
            implementation.domain,
            ClientCredential(
                implementation.client_id,
                implementation.client_secret,
                implementation.name,
            ),
            AuthorizationServer(OAUTH2_AUTHORIZE_NEW, OAUTH2_TOKEN_NEW),
        )

    @property
    @override
    def extra_authorize_data(self) -> dict[str, str]:
        """Request appliance state and control permissions."""
        return {"scope": "openid mcs_thirdparty_read mcs_thirdparty_write"}


class AsyncConfigEntryAuth(AbstractAuth):
    """Provide Miele authentication tied to an OAuth2 based config entry."""

    def __init__(
        self,
        websession: ClientSession,
        oauth_session: config_entry_oauth2_flow.OAuth2Session,
    ) -> None:
        """Initialize Miele auth."""
        super().__init__(websession, MIELE_API)
        self._oauth_session = oauth_session

    @override
    async def async_get_access_token(self) -> str:
        """Return a valid access token."""

        await self._oauth_session.async_ensure_token_valid()
        return cast(str, self._oauth_session.token["access_token"])
