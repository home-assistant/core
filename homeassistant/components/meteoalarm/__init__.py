"""The MeteoAlarm integration."""

from meteoalarmapi import ServerError, UnexpectedError

from homeassistant.const import CONF_LATITUDE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import CONF_GEOCODES, CONF_PROVINCE, CONF_PROVINCE_CONFIRMED, PLATFORMS
from .coordinator import MeteoAlarmConfigEntry, MeteoAlarmCoordinator, create_client


async def async_setup_entry(hass: HomeAssistant, entry: MeteoAlarmConfigEntry) -> None:
    """Set up MeteoAlarm from a config entry."""
    api = create_client(
        hass,
        entry.data,
        # Until a region name has matched as a whole, it may be only part of
        # an area name, as earlier meteoalarmapi versions allowed
        partial=(
            CONF_PROVINCE in entry.data
            and not entry.data.get(CONF_PROVINCE_CONFIRMED, False)
        ),
    )
    coordinator = MeteoAlarmCoordinator(hass, entry, api)

    if CONF_LATITUDE in entry.data:
        try:
            await coordinator.async_update_geocodes()
        except (ServerError, UnexpectedError) as err:
            # Without any areas, warnings given only as EMMA_ID codes would be
            # missed; stored ones are kept until the next try
            if CONF_GEOCODES not in entry.data:
                raise ConfigEntryNotReady(
                    f"Error fetching the MeteoAlarm areas: {err}"
                ) from err

    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: MeteoAlarmConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
