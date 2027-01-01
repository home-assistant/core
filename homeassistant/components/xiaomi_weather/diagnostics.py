"""Diagnostics support for Xiaomi Weather."""

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, CONF_NAME
from homeassistant.core import HomeAssistant

from .const import CONF_CITY_ID
from .coordinator import XiaomiWeatherConfigEntry

TO_REDACT = {
    CONF_CITY_ID,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_NAME,
    # The location can be worked out from the sunrise and sunset times.
    "sun_rise_set",
}

# The raw response and the alerts can reveal the location in free-form strings.
WEATHER_FIELDS = ("current", "forecast_daily", "forecast_hourly", "air_quality")


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: XiaomiWeatherConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    diagnostics: dict[str, Any] = {"entry_data": dict(entry.data)}

    # An entry that is not loaded has no coordinator, so report the entry alone.
    if entry.state is ConfigEntryState.LOADED:
        coordinator = entry.runtime_data
        diagnostics["last_update_success"] = coordinator.last_update_success
        data = asdict(coordinator.data)
        diagnostics["data"] = {field: data[field] for field in WEATHER_FIELDS}

    return async_redact_data(diagnostics, TO_REDACT)
