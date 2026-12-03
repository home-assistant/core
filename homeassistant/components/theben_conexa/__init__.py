"""The Theben Conexa Smartmeter gateway integration."""

import asyncio
import logging

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .const import CONF_QUERY_OFFSET, DEFAULT_QUERY_OFFSET
from .coordinator import SmgwSensorCoordinator, ThebenConfigEntry

_LOGGER = logging.getLogger(__name__)

_PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ThebenConfigEntry) -> None:
    """Set up Theben Conexa Smartmeter gateway from a config entry."""

    query_offset: int = entry.options.get(CONF_QUERY_OFFSET, DEFAULT_QUERY_OFFSET)
    if query_offset > 0:
        _LOGGER.debug(
            "Delaying initial setup of Conexa entry %s by %s seconds",
            entry.title,
            query_offset,
        )
        await asyncio.sleep(query_offset)

    coordinator = SmgwSensorCoordinator(hass, entry)
    await coordinator.async_init()
    entry.runtime_data = coordinator

    # first_refresh means get initial data
    await coordinator.async_config_entry_first_refresh()

    await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: ThebenConfigEntry) -> None:
    """Unload a config entry.

    The Conexa http based query protocol does not need any cleanup
    """
    await hass.config_entries.async_unload_platforms_or_raise(entry, _PLATFORMS)
