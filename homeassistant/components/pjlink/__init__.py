"""The PJLink integration."""

from aiopjlink2 import PJLink

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_PORT, Platform
from homeassistant.core import HomeAssistant

_PLATFORMS: list[Platform] = [Platform.MEDIA_PLAYER]

type PJLinkConfigEntry = ConfigEntry[PJLink]


async def async_setup_entry(hass: HomeAssistant, entry: PJLinkConfigEntry) -> None:
    """Set up PJLink from a config entry."""

    client = PJLink(
        entry.data[CONF_HOST],
        entry.data[CONF_PORT],
        entry.data.get(CONF_PASSWORD),
        idle_timeout_seconds=2,
    )

    entry.runtime_data = client

    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: PJLinkConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, _PLATFORMS)
    await entry.runtime_data.close()
