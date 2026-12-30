"""Diagnostics support for the LibreSync integration."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from . import LibreSyncConfigEntry

TO_REDACT = {CONF_HOST}
# Raw frames the library could not decode may carry anything.
TO_REDACT_CLIENT = {"unknown_frames"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: LibreSyncConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    client_data: dict[str, Any] | None = None
    # A setup that failed can leave a disconnected client in runtime_data.
    if entry.state is ConfigEntryState.LOADED:
        client_data = async_redact_data(
            entry.runtime_data.diagnostics(), TO_REDACT_CLIENT
        )
    return {
        "entry": {"data": async_redact_data(dict(entry.data), TO_REDACT)},
        "client": client_data,
    }
