"""Diagnostics support for the MeteoAlarm integration."""

from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .coordinator import MeteoAlarmConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MeteoAlarmConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    diagnostics: dict[str, Any] = {"entry_data": dict(entry.data)}

    # An entry that is not loaded has no coordinator, so report the entry alone.
    if entry.state is ConfigEntryState.LOADED:
        coordinator = entry.runtime_data
        diagnostics["last_update_success"] = coordinator.last_update_success
        diagnostics["alert"] = coordinator.data

    return diagnostics
