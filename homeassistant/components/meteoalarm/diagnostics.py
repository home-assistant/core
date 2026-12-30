"""Diagnostics support for the MeteoAlarm integration."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant

from .const import CONF_GEOCODES
from .coordinator import MeteoAlarmConfigEntry

# A location's point, and its areas, which also hold the point
TO_REDACT = {CONF_LATITUDE, CONF_LONGITUDE, CONF_GEOCODES}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MeteoAlarmConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    diagnostics: dict[str, Any] = {
        "entry_data": async_redact_data(entry.data, TO_REDACT)
    }

    # An entry that is not loaded has no coordinator, so report the entry alone.
    if entry.state is ConfigEntryState.LOADED:
        coordinator = entry.runtime_data
        diagnostics["last_update_success"] = coordinator.last_update_success
        diagnostics["alerts"] = coordinator.data

    return diagnostics
