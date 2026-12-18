"""API for Smappee bound to Home Assistant OAuth."""

from asyncio import run_coroutine_threadsafe
from typing import TYPE_CHECKING

from pysmappee import api

from homeassistant import core
from homeassistant.const import CONF_PLATFORM
from homeassistant.helpers import config_entry_oauth2_flow

from .const import DOMAIN, TOKEN_REFRESH_TIMEOUT

if TYPE_CHECKING:
    from . import SmappeeConfigEntry


class ConfigEntrySmappeeApi(api.SmappeeApi):
    """Provide Smappee authentication tied to an OAuth2 based config entry."""

    def __init__(
        self,
        hass: core.HomeAssistant,
        config_entry: SmappeeConfigEntry,
        session: config_entry_oauth2_flow.OAuth2Session,
    ) -> None:
        """Initialize Smappee Auth."""
        self.hass = hass
        self.config_entry = config_entry
        self.session = session

        platform_to_farm = {
            "PRODUCTION": 1,
            "ACCEPTANCE": 2,
            "DEVELOPMENT": 3,
        }
        super().__init__(
            None,
            None,
            token=self.session.token,
            # Uses legacy hass.data[DOMAIN] pattern
            # pylint: disable-next=home-assistant-use-runtime-data
            farm=platform_to_farm[hass.data[DOMAIN][CONF_PLATFORM]],
        )

    def refresh_tokens(self) -> dict:
        """Refresh and return new Smappee tokens using Home Assistant OAuth2 session."""
        future = run_coroutine_threadsafe(
            self.session.async_ensure_token_valid(), self.hass.loop
        )
        try:
            future.result(timeout=TOKEN_REFRESH_TIMEOUT)
        except TimeoutError:
            future.cancel()
            raise

        return self.session.token
