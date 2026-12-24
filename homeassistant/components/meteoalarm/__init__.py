"""The MeteoAlarm integration."""

from meteoalarmapi.aio import AsyncMeteoalert

from homeassistant.const import CONF_COUNTRY, CONF_LANGUAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_PROVINCE, CONF_PROVINCE_CONFIRMED, PLATFORMS
from .coordinator import MeteoAlarmConfigEntry, MeteoAlarmCoordinator


async def async_setup_entry(hass: HomeAssistant, entry: MeteoAlarmConfigEntry) -> None:
    """Set up MeteoAlarm from a config entry."""
    api = AsyncMeteoalert(
        entry.data[CONF_COUNTRY],
        entry.data[CONF_PROVINCE],
        entry.data[CONF_LANGUAGE],
        session=async_get_clientsession(hass),
        # Until the name has matched as a whole, it may be only part of an
        # area name, as earlier meteoalarmapi versions allowed
        partial=not entry.data.get(CONF_PROVINCE_CONFIRMED, False),
    )
    coordinator = MeteoAlarmCoordinator(hass, entry, api)

    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: MeteoAlarmConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
