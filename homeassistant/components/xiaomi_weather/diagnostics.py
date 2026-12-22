"""Diagnostics support for Xiaomi Weather."""

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant

from .coordinator import XiaomiWeatherConfigEntry

TO_REDACT = {CONF_LATITUDE, CONF_LONGITUDE}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: XiaomiWeatherConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    diagnostics: dict[str, Any] = {
        "entry_data": async_redact_data(entry.data, TO_REDACT)
    }

    # An entry that is not loaded has no coordinator, so report the entry alone.
    if entry.state is ConfigEntryState.LOADED:
        coordinator = entry.runtime_data
        diagnostics["last_update_success"] = coordinator.last_update_success
        data = asdict(coordinator.data)
        # The raw response repeats the coordinates inside free-form strings.
        del data["raw"]
        diagnostics["data"] = data

    return diagnostics
