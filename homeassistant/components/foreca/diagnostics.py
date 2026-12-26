"""Diagnostics support for the Foreca integration."""

from dataclasses import asdict, fields
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY, CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant

from .coordinator import ForecaConfigEntry, ForecaCoordinator

# A location's unique ID holds its coordinates.
TO_REDACT = {CONF_API_KEY, CONF_LATITUDE, CONF_LONGITUDE, "unique_id"}


def _coordinator_diagnostics(coordinator: ForecaCoordinator[Any]) -> dict[str, Any]:
    """Return the state of one coordinator."""
    return {
        "last_update_success": coordinator.last_update_success,
        "data": None if coordinator.data is None else asdict(coordinator.data),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ForecaConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    diagnostics: dict[str, Any] = {"entry": entry.as_dict()}

    # An entry that is not loaded has no coordinators, so report the entry alone.
    if entry.state is ConfigEntryState.LOADED:
        diagnostics["locations"] = {
            subentry_id: {
                field.name: _coordinator_diagnostics(getattr(coordinators, field.name))
                for field in fields(coordinators)
            }
            for subentry_id, coordinators in entry.runtime_data.items()
        }

    return async_redact_data(diagnostics, TO_REDACT)
