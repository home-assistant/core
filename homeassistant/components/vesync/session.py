"""Persist the VeSync session for accounts that require MFA."""

from typing import TYPE_CHECKING

from pyvesync import VeSync

from homeassistant.core import HomeAssistant

from .const import (
    CONF_ACCOUNT_ID,
    CONF_COUNTRY_CODE,
    CONF_CURRENT_REGION,
    CONF_SESSION_TOKEN,
)

if TYPE_CHECKING:
    from .coordinator import VesyncConfigEntry

SESSION_KEYS = frozenset(
    (CONF_SESSION_TOKEN, CONF_ACCOUNT_ID, CONF_COUNTRY_CODE, CONF_CURRENT_REGION)
)


def session_data(manager: VeSync) -> dict[str, str]:
    """Return the account session from the manager."""
    credentials = manager.output_credentials_dict()
    if not credentials:
        return {}
    return {
        CONF_SESSION_TOKEN: credentials["token"],
        CONF_ACCOUNT_ID: credentials["account_id"],
        CONF_COUNTRY_CODE: credentials["country_code"],
        CONF_CURRENT_REGION: credentials["current_region"],
    }


def persist_session(
    hass: HomeAssistant, entry: VesyncConfigEntry, manager: VeSync
) -> None:
    """Store a refreshed session only for an entry already using MFA."""
    if CONF_SESSION_TOKEN not in entry.data:
        return
    current = session_data(manager)
    if current and any(entry.data.get(key) != value for key, value in current.items()):
        hass.config_entries.async_update_entry(entry, data={**entry.data, **current})
