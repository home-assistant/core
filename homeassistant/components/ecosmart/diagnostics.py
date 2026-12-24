"""Diagnostics support for the ecosmart integration."""

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_API_KEY
from homeassistant.core import HomeAssistant

from .coordinator import EcosmartConfigEntry

TO_REDACT = {
    CONF_API_KEY,
    "account_ref",
    "icp",
    "key_prefix",
    "label",
    # The title is the key's label and the unique ID is the account reference
    "title",
    "unique_id",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: EcosmartConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    diagnostics: dict[str, Any] = {"entry": entry.as_dict()}

    # An entry that is not loaded has no coordinator, so report the entry alone.
    if entry.state is ConfigEntryState.LOADED:
        coordinator = entry.runtime_data
        diagnostics["identity"] = asdict(coordinator.identity)
        diagnostics["spot"] = {
            poc: asdict(spot) for poc, spot in coordinator.data.items()
        }

    return async_redact_data(diagnostics, TO_REDACT)
