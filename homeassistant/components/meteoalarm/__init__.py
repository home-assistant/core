"""The MeteoAlarm integration."""

from meteoalarmapi import ServerError, UnexpectedError

from homeassistant.const import CONF_LATITUDE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import (
    CONF_GEOCODES,
    CONF_PROVINCE,
    CONF_PROVINCE_CONFIRMED,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import MeteoAlarmConfigEntry, MeteoAlarmCoordinator, create_client
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the MeteoAlarm integration."""
    async_setup_services(hass)
    return True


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

    if CONF_LATITUDE in entry.data and CONF_GEOCODES not in entry.data:
        # Without any areas, warnings given only as EMMA_ID codes would be
        # missed. Once stored, the coordinator keeps them up to date.
        try:
            await coordinator.async_update_geocodes()
        except (ServerError, UnexpectedError) as err:
            raise ConfigEntryNotReady(
                f"Error fetching the MeteoAlarm areas: {err}"
            ) from err

    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator

    # Keep updating for the get_warnings action if the binary sensor is disabled
    entry.async_on_unload(coordinator.async_add_listener(lambda: None))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: MeteoAlarmConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
