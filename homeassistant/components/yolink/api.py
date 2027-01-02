"""API helpers for the YoLink integration."""

from dataclasses import dataclass

from aiohttp import ClientSession
from yolink.auth_mgr import YoLinkAuthMgr
from yolink.cloud_client import YoLinkCloudClinet
from yolink.exception import YoLinkApiCode, YoLinkAuthFailError, YoLinkClientError

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import OAuth2TokenRequestReauthError
from homeassistant.helpers import config_entry_oauth2_flow


@dataclass(frozen=True)
class YoLinkHomeInfo:
    """Identity of a YoLink home."""

    id: str
    name: str | None


async def async_get_home_info(auth_mgr: YoLinkAuthMgr) -> YoLinkHomeInfo:
    """Look up a home without loading devices or connecting to MQTT."""
    response = await YoLinkCloudClinet(auth_mgr).async_get_home_info()
    if not isinstance(response.data, dict):
        raise YoLinkClientError("invalid_response", "Invalid home information")
    home_id = response.data.get("id")
    if not isinstance(home_id, str) or not home_id:
        raise YoLinkClientError("invalid_response", "Invalid home ID")
    name = response.data.get("name")
    return YoLinkHomeInfo(home_id, name if isinstance(name, str) else None)


class ConfigEntryAuth(YoLinkAuthMgr):
    """Provide yolink authentication tied to an OAuth2 based config entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        websession: ClientSession,
        oauth2Session: config_entry_oauth2_flow.OAuth2Session,
    ) -> None:
        """Initialize yolink Auth."""
        self.hass = hass
        self.oauth_session = oauth2Session
        super().__init__(websession)

    def access_token(self) -> str:
        """Return the access token."""
        return self.oauth_session.token["access_token"]

    async def check_and_refresh_token(self) -> str:
        """Check the token."""
        try:
            await self.oauth_session.async_ensure_token_valid()
        except OAuth2TokenRequestReauthError as err:
            raise YoLinkAuthFailError(
                YoLinkApiCode.AUTH_FAILED.value,
                "YoLink account requires reauthentication",
            ) from err
        return self.access_token()
