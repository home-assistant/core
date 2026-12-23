"""Diagnostics support for the ecosmart integration."""

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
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
    coordinator = entry.runtime_data
    return async_redact_data(
        {
            "entry": entry.as_dict(),
            "identity": asdict(coordinator.identity),
            "spot": {poc: asdict(spot) for poc, spot in coordinator.data.items()},
        },
        TO_REDACT,
    )
