"""Diagnostics support for the Met Éireann integration."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant

from .coordinator import MetEireannConfigEntry

TO_REDACT = {CONF_LATITUDE, CONF_LONGITUDE}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MetEireannConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    diagnostics: dict[str, Any] = {"entry_data": dict(entry.data)}

    # An entry that is not loaded has no coordinator, so report the entry alone.
    if entry.state is ConfigEntryState.LOADED:
        coordinator = entry.runtime_data
        diagnostics["last_update_success"] = coordinator.last_update_success
        # Setup does not fail when the first update does, so there may be no data.
        if (data := coordinator.data) is not None:
            diagnostics["current_weather"] = data.current_weather_data
            diagnostics["daily_forecast"] = data.daily_forecast
            diagnostics["hourly_forecast"] = data.hourly_forecast

    return async_redact_data(diagnostics, TO_REDACT)
