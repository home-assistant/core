"""API for Honeywell Lyric bound to Home Assistant OAuth."""

from typing import cast, override

from aiohttp import ClientSession, encode_basic_auth
from aiolyric import Lyric
from aiolyric.client import LyricClient

from homeassistant.components.application_credentials import AuthImplementation
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession


class OAuth2SessionLyric(config_entry_oauth2_flow.OAuth2Session):
    """OAuth2Session for Lyric."""

    async def force_refresh_token(self) -> None:
        """Force a token refresh."""
        new_token = await self.implementation.async_refresh_token(self.token)

        self.hass.config_entries.async_update_entry(
            self.config_entry, data={**self.config_entry.data, "token": new_token}
        )


class ConfigEntryLyricClient(LyricClient):
    """Provide Honeywell Lyric authentication tied to an OAuth2 based config entry."""

    def __init__(
        self,
        websession: ClientSession,
        oauth_session: config_entry_oauth2_flow.OAuth2Session,
    ) -> None:
        """Initialize Honeywell Lyric auth."""
        super().__init__(websession)
        self._oauth_session = oauth_session

    @override
    async def async_get_access_token(self) -> str:
        """Return a valid access token."""
        await self._oauth_session.async_ensure_token_valid()

        return self._oauth_session.token["access_token"]


class AccessTokenLyricClient(LyricClient):
    """Provide Honeywell Lyric authentication with a token that has no config entry yet."""

    def __init__(self, websession: ClientSession, access_token: str) -> None:
        """Initialize Honeywell Lyric auth."""
        super().__init__(websession)
        self._access_token = access_token

    @override
    async def async_get_access_token(self) -> str:
        """Return the access token."""
        return self._access_token


def get_account_id(lyric: Lyric) -> str | None:
    """Return the ID of the signed-in user, if Honeywell marks one as current."""
    for location in lyric.locations:
        for user in location.users:
            # User.is_current_user is True when Honeywell leaves the flag out
            if user.attributes.get("isCurrentUser") and user.user_id is not None:
                return str(user.user_id)
    return None


class LyricLocalOAuth2Implementation(
    AuthImplementation,
):
    """Lyric Local OAuth2 implementation."""

    @property
    @override
    def extra_authorize_data(self) -> dict:
        """Prompt the user to choose between Resideo and First Alert apps."""
        return {"appSelect": "1"}

    @override
    async def _token_request(self, data: dict) -> dict:
        """Make a token request."""
        session = async_get_clientsession(self.hass)

        data["client_id"] = self.client_id

        if self.client_secret is not None:
            data["client_secret"] = self.client_secret

        headers = {
            "Authorization": encode_basic_auth(self.client_id, self.client_secret),
            "Content-Type": "application/x-www-form-urlencoded",
        }

        resp = await session.post(self.token_url, headers=headers, data=data)
        resp.raise_for_status()
        return cast(dict, await resp.json())
