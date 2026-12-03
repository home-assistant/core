"""The Collection Image integration."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import CONF_MEDIA, DOMAIN
from .services import async_setup_services

PLATFORMS: list[Platform] = [Platform.IMAGE]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up is called when Home Assistant is loading our component."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Set up from a config entry."""

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Move the media selection into options."""
    if entry.version == 1:
        data = dict(entry.data)
        media = data.pop(CONF_MEDIA)
        options = dict(entry.options)
        options.setdefault(CONF_MEDIA, [media] if isinstance(media, dict) else media)
        hass.config_entries.async_update_entry(
            entry,
            data=data,
            options=options,
            version=2,
        )
