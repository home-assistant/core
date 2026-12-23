"""Diagnostics support for Philips Dynalite."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .bridge import DynaliteConfigEntry

TO_REDACT = {CONF_HOST}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: DynaliteConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    entity_registry = er.async_get(hass)
    entities = []
    # Sorted, as the registry order depends on which platform loaded first
    for entity_entry in sorted(
        er.async_entries_for_config_entry(entity_registry, entry.entry_id),
        key=lambda entity_entry: entity_entry.entity_id,
    ):
        state = hass.states.get(entity_entry.entity_id)
        state_dict = None
        if state:
            state_dict = dict(state.as_dict())
            # The context can identify the user who last changed the entity
            state_dict.pop("context")
        entities.append(
            {
                "entity_id": entity_entry.entity_id,
                "unique_id": entity_entry.unique_id,
                "disabled_by": entity_entry.disabled_by,
                "state": state_dict,
            }
        )
    return {
        "config": async_redact_data(dict(entry.data), TO_REDACT),
        # There is no bridge if setup failed or the entry was unloaded, but it is
        # still there, and maybe connected, if the entry failed to unload
        "connected": hasattr(entry, "runtime_data")
        and entry.runtime_data.dynalite_devices.connected,
        "entities": entities,
    }
