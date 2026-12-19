"""Diagnostics support for Schlage."""

from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import SchlageCombinedConfigEntry, SenseCoordinator


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    config_entry: SchlageCombinedConfigEntry,
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = config_entry.runtime_data
    if isinstance(coordinator, SenseCoordinator):
        return {"connection": "bluetooth", "available": coordinator.last_update_success}
    # NOTE: Schlage diagnostics are already redacted.
    return {"locks": [ld.lock.get_diagnostics() for ld in coordinator.data.values()]}
