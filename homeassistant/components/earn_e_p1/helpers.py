"""Helpers for the EARN-E P1 Meter integration."""

from types import MappingProxyType
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant

if TYPE_CHECKING:
    from . import EarnEP1ConfigEntry


async def async_remove_ignored_entry(
    hass: HomeAssistant, entry: EarnEP1ConfigEntry
) -> None:
    """Remove an ignored entry that a configured entry takes the place of.

    Removing an entry rediscovers its discovery keys. Validating the dongle then
    could take the UDP port while the configured entry loads, so drop them first.
    """
    hass.config_entries.async_update_entry(entry, discovery_keys=MappingProxyType({}))
    await hass.config_entries.async_remove(entry.entry_id)
