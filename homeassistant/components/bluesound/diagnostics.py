"""Diagnostics support for Bluesound."""

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from .coordinator import BluesoundConfigEntry

TO_REDACT = {"mac", "stream_url", "unique_id", "url"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, config_entry: BluesoundConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = config_entry.runtime_data.coordinator
    data = coordinator.data

    return async_redact_data(
        {
            "config_entry": config_entry.as_dict(),
            "last_update_success": coordinator.last_update_success,
            "sync_status": asdict(data.sync_status),
            "status": asdict(data.status),
            "presets": [asdict(preset) for preset in data.presets],
            "inputs": [asdict(input_) for input_ in data.inputs],
        },
        TO_REDACT,
    )
