"""The WAVIoT HOME integration."""

from aiowaviot_home import WaviotAccount, WaviotClient, WaviotTokens

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_JWT, CONF_REFRESH_TOKEN
from .coordinator import WaviotConfigEntry, WaviotCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: WaviotConfigEntry) -> None:
    """Set up WAVIoT HOME from a config entry."""

    def _save_tokens(tokens: WaviotTokens) -> None:
        """Persist rotated tokens: the refresh token is single-use."""
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_JWT: tokens.jwt,
                CONF_REFRESH_TOKEN: tokens.refresh,
            },
        )

    account = WaviotAccount(
        WaviotClient(async_get_clientsession(hass)),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        WaviotTokens(jwt=entry.data[CONF_JWT], refresh=entry.data[CONF_REFRESH_TOKEN]),
        _save_tokens,
    )
    coordinator = WaviotCoordinator(hass, entry, account)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: WaviotConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
