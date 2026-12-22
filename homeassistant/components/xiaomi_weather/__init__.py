"""The Xiaomi Weather integration."""

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import XiaomiWeatherConfigEntry, XiaomiWeatherCoordinator
from .services import async_setup_services

PLATFORMS = [Platform.SENSOR, Platform.WEATHER]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions for Xiaomi Weather."""
    async_setup_services(hass)
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: XiaomiWeatherConfigEntry
) -> None:
    """Fetch initial data before setting up platforms."""
    coordinator = XiaomiWeatherCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(
    hass: HomeAssistant, entry: XiaomiWeatherConfigEntry
) -> None:
    """Unload entities and their coordinator subscriptions."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
