"""Diagnostics support for the ZAMG integration."""

from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .coordinator import ZamgConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ZamgConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    diagnostics: dict[str, Any] = {"entry_data": dict(entry.data)}

    # An entry that is not loaded has no coordinator, so report the entry alone.
    if entry.state is ConfigEntryState.LOADED:
        coordinator = entry.runtime_data.coordinator
        diagnostics["last_update_success"] = coordinator.last_update_success
        diagnostics["data"] = coordinator.data

    return diagnostics
