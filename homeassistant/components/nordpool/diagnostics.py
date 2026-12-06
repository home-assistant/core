"""Diagnostics support for Nord Pool."""

from typing import Any

from homeassistant.core import HomeAssistant

from . import NordPoolConfigEntry
from .cheapest_window import async_get_request


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: NordPoolConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for Nord Pool config entry."""
    request = async_get_request(hass, entry.entry_id)

    return {
        "raw": entry.runtime_data.data.raw,
        "cheapest_window_request": (
            {
                "duration_hours": request.duration.total_seconds() / 3600,
                "search_start": request.search_start.isoformat(),
                "search_end": request.search_end.isoformat(),
            }
            if request is not None
            else None
        ),
    }
