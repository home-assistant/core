"""The MeteoAlarm integration."""

from meteoalarmapi import Meteoalert

from homeassistant.const import CONF_COUNTRY, CONF_LANGUAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from .const import CONF_PROVINCE, CONF_PROVINCE_CONFIRMED, DOMAIN, PLATFORMS
from .coordinator import (
    MeteoAlarmConfigEntry,
    MeteoAlarmCoordinator,
    partial_province_issue_id,
)


async def async_setup_entry(hass: HomeAssistant, entry: MeteoAlarmConfigEntry) -> None:
    """Set up MeteoAlarm from a config entry."""
    api = Meteoalert(
        entry.data[CONF_COUNTRY],
        entry.data[CONF_PROVINCE],
        entry.data[CONF_LANGUAGE],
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


async def async_remove_entry(hass: HomeAssistant, entry: MeteoAlarmConfigEntry) -> None:
    """Remove the entry's repair issue, if any."""
    ir.async_delete_issue(hass, DOMAIN, partial_province_issue_id(entry.entry_id))
