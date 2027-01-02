"""UniFi Network WLAN ID helper.

UniFi Network 11 gives WLANs a new ID and keeps the old one as legacy ID.
Make sure WLAN entities and devices follow their WLAN to the new ID.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from aiounifi.interfaces.api_handlers import ItemEvent
from aiounifi.models.wlan import Wlan

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr, entity_registry as er

from ..const import DOMAIN, LOGGER

if TYPE_CHECKING:
    from .hub import UnifiHub


class UnifiWlanIdHelper:
    """UniFi Network integration handling WLANs that got a new ID."""

    def __init__(self, hub: UnifiHub) -> None:
        """Initialize the UniFi WLAN ID helper."""
        self.hub = hub
        self._renumbered_wlans: set[str] = set()
        """New IDs of WLANs whose entities are moved by a scheduled reload."""

    @callback
    def initialize(self) -> None:
        """Move the loaded WLANs and watch for new ones."""
        self._move_renumbered_wlans()
        self.hub.config.entry.async_on_unload(
            self.hub.api.wlans.subscribe(self._async_wlan_added, ItemEvent.ADDED)
        )

    @callback
    def is_renumbered(self, obj_id: str) -> bool:
        """Return if the object is a WLAN that waits for the reload to move it."""
        return obj_id in self._renumbered_wlans

    @callback
    def _async_wlan_to_move(
        self, wlan: Wlan
    ) -> tuple[dict[str, str], dr.DeviceEntry | None] | None:
        """Return what a WLAN still has by its ID from before UniFi Network 11.

        That is the new unique IDs by entity ID, and the device. The registries
        are saved separately, so a crash can leave only one of them to move.
        A WLAN that was already added again by its new ID is left alone, as those
        entities can be in use.
        """
        raw: Mapping[str, Any] = wlan.raw
        if (legacy_id := raw.get("legacy_id")) is None:
            return None
        device_registry = dr.async_get(self.hub.hass)
        entity_registry = er.async_get(self.hub.hass)
        entry_id = self.hub.config.entry.entry_id
        old_device = device_registry.async_get_device_by_identifier(
            (DOMAIN, legacy_id), entry_id
        )
        if old_device and device_registry.async_get_device_by_identifier(
            (DOMAIN, wlan.id), entry_id
        ):
            return None
        new_unique_ids: dict[str, str] = {}
        for entity in er.async_entries_for_config_entry(entity_registry, entry_id):
            if not entity.unique_id.endswith(f"-{legacy_id}"):
                continue
            unique_id = entity.unique_id.replace(legacy_id, wlan.id)
            if entity_registry.async_get_entity_id(entity.domain, DOMAIN, unique_id):
                return None
            new_unique_ids[entity.entity_id] = unique_id
        if not new_unique_ids and old_device is None:
            return None
        return new_unique_ids, old_device

    @callback
    def _move_renumbered_wlans(self) -> None:
        """Move WLANs to the ID UniFi Network 11 gave them."""
        device_registry = dr.async_get(self.hub.hass)
        entity_registry = er.async_get(self.hub.hass)
        for wlan in self.hub.api.wlans.values():
            if (to_move := self._async_wlan_to_move(wlan)) is None:
                continue
            new_unique_ids, device = to_move
            LOGGER.info("Moving UniFi WLAN %s to its new ID %s", wlan.name, wlan.id)
            for entity_id, unique_id in new_unique_ids.items():
                entity_registry.async_update_entity(entity_id, new_unique_id=unique_id)
            if device:
                device_registry.async_update_device(
                    device.id, new_identifiers={(DOMAIN, wlan.id)}
                )

    @callback
    def _async_wlan_added(self, event: ItemEvent, obj_id: str) -> None:
        """Reload when WLANs are renumbered, as loaded entities use the old ID."""
        if self._async_wlan_to_move(self.hub.api.wlans[obj_id]) is None:
            return
        reload_scheduled = bool(self._renumbered_wlans)
        self._renumbered_wlans.add(obj_id)
        if not reload_scheduled:
            self.hub.hass.config_entries.async_schedule_reload(
                self.hub.config.entry.entry_id
            )
