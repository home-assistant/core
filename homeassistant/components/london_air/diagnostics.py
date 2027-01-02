"""Diagnostics support for the London Air integration."""

from dataclasses import asdict
from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import LondonAirConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: LondonAirConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    return {
        "entry_options": dict(entry.options),
        "data": asdict(coordinator.data),
    }
