"""Support for OpenWRT (luci) routers."""

import logging
from typing import Any, override

from homeassistant.components.device_tracker import ScannerEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import LuciConfigEntry, LuciCoordinator

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LuciConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up device tracker for OpenWrt (luci) component."""
    coordinator = entry.runtime_data

    @callback
    def _async_add_new_devices() -> None:
        """Rename the devices of renamed clients and add new clients."""
        # Done here because disabled trackers do not listen to the coordinator
        device_registry = dr.async_get(hass)
        for mac, device in coordinator.data.items():
            if (
                device.hostname
                and (
                    device_entry := device_registry.async_get_device_by_connection(
                        (dr.CONNECTION_NETWORK_MAC, mac), entry.entry_id
                    )
                )
                and device_entry.name != device.hostname
            ):
                device_registry.async_update_device(
                    device_entry.id, name=device.hostname
                )
        if new_macs := coordinator.data.keys() - coordinator.tracked_macs:
            coordinator.tracked_macs.update(new_macs)
            async_add_entities(
                LuciScannerEntity(coordinator, mac, coordinator.data[mac])
                for mac in new_macs
            )

    _async_add_new_devices()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_devices))


class LuciScannerEntity(CoordinatorEntity[LuciCoordinator], ScannerEntity):
    """Representation of a device connected to an OpenWrt router."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: LuciCoordinator,
        mac: str,
        device: Any,
    ) -> None:
        """Initialize the scanner entity."""
        super().__init__(coordinator)
        self._mac = mac
        self._attr_unique_id = f"{coordinator.config_entry.entry_id}_{mac}"
        self._attr_mac_address = mac
        self._attr_hostname = device.hostname
        self._attr_ip_address = device.ip
        connection = (dr.CONNECTION_NETWORK_MAC, mac)
        self._attr_device_info = DeviceInfo(connections={connection})
        if device.hostname:
            self._attr_device_info.name = device.hostname
        elif not dr.async_get(coordinator.hass).async_get_device_by_connection(
            connection, coordinator.config_entry.entry_id
        ):
            # Only name a new device by MAC, an existing device keeps its name
            self._attr_device_info.name = mac

    @property
    @override
    def unique_id(self) -> str | None:
        """Return the unique ID of the entity."""
        return self._attr_unique_id

    @property
    @override
    def is_connected(self) -> bool:
        """Return true if the device is connected to the router."""
        return self._mac in self.coordinator.data

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if self._mac in self.coordinator.data:
            device = self.coordinator.data[self._mac]
            self._attr_hostname = device.hostname
            self._attr_ip_address = device.ip
        super()._handle_coordinator_update()
