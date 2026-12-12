"""Diagnostics support for the LibreSync integration."""

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from . import LibreSyncConfigEntry

TO_REDACT = {CONF_HOST}
# Raw frames the library could not decode may carry anything.
TO_REDACT_CLIENT = {"unknown_frames"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: LibreSyncConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry.

    The library redacts its own part. The UDN stays: it is the entry's
    identity, and its node part is random, not the hub's MAC.
    """
    return {
        "entry": {
            "title": entry.title,
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "unique_id": entry.unique_id,
        },
        "client": async_redact_data(entry.runtime_data.diagnostics(), TO_REDACT_CLIENT),
    }
