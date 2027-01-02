"""The OpenWrt (ubus) integration."""

import asyncio

from homeassistant.components.device_tracker import DOMAIN as DEVICE_TRACKER_DOMAIN
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback, split_entity_id
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.device_registry import AnyDeviceEntry
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.typing import ConfigType

from .const import CONF_DHCP_SOFTWARE, CONF_SCOPE, DOMAIN, Scope
from .coordinator import UbusConfigEntry, UbusDataUpdateCoordinator, async_get_ubus_data

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [Platform.DEVICE_TRACKER]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the OpenWrt (ubus) integration."""
    data = async_get_ubus_data(hass)

    @callback
    def _async_entry_changed(change: ConfigEntryChange, entry: UbusConfigEntry) -> None:
        """Recheck the clients when an entry is added, removed or changes state."""
        if entry.domain == DOMAIN:
            data.async_update()

    entity_registry = er.async_get(hass)
    pending_update: asyncio.Handle | None = None

    @callback
    def _has_tracker(mac: str) -> bool:
        return (
            entity_registry.async_get_entity_id(DEVICE_TRACKER_DOMAIN, DOMAIN, mac)
            is not None
        )

    @callback
    def _async_release_deleted_trackers() -> None:
        """Let any entry track a client again once its tracker was deleted."""
        nonlocal pending_update
        pending_update = None
        for mac in [mac for mac in data.owners if not _has_tracker(mac)]:
            del data.owners[mac]
        if not all(_has_tracker(mac) for mac in data.clients):
            data.async_update()

    @callback
    def _async_tracker_removed(
        event: Event[er.EventEntityRegistryUpdatedData],
    ) -> None:
        nonlocal pending_update
        # Deferred, so a device removed with the tracker is gone first, and
        # shared by all trackers removed together.
        if pending_update is None:
            pending_update = hass.loop.call_soon(_async_release_deleted_trackers)

    @callback
    def _is_tracker_removed(event_data: er.EventEntityRegistryUpdatedData) -> bool:
        return (
            event_data["action"] == "remove"
            and split_entity_id(event_data["entity_id"])[0] == DEVICE_TRACKER_DOMAIN
        )

    async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, _async_entry_changed)
    hass.bus.async_listen(
        er.EVENT_ENTITY_REGISTRY_UPDATED,
        _async_tracker_removed,
        event_filter=_is_tracker_removed,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Set up ubus from a config entry."""
    coordinator = UbusDataUpdateCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    data = async_get_ubus_data(hass)
    data.coordinators[entry.entry_id] = coordinator

    @callback
    def _async_remove_coordinator() -> None:
        del data.coordinators[entry.entry_id]
        # Its trackers stay in the entity registry, which keeps other entries
        # from creating them while it is not loaded.
        for mac in [m for m, owner in data.owners.items() if owner == entry.entry_id]:
            del data.owners[mac]
        # A cancelled setup changes the entry's state before this cleanup.
        data.async_update()

    entry.async_on_unload(_async_remove_coordinator)
    entry.async_on_unload(coordinator.async_add_listener(data.async_update))
    data.async_update()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_migrate_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Migrate an old config entry."""
    if entry.version == 1:
        # Names are read from whichever lease store the router has.
        data = {k: v for k, v in entry.data.items() if k != CONF_DHCP_SOFTWARE}
        hass.config_entries.async_update_entry(
            entry, data=data, version=2, minor_version=1
        )
    if entry.minor_version < 2:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_SCOPE: Scope.WIFI}, minor_version=2
        )


async def async_unload_entry(hass: HomeAssistant, entry: UbusConfigEntry) -> None:
    """Unload a config entry."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, config_entry: UbusConfigEntry, device_entry: AnyDeviceEntry
) -> bool:
    """Allow removing a client device which no loaded entry sees connected."""
    if not isinstance(device_entry, dr.DeviceEntry):
        # This integration does not create child devices.
        return False
    connected = {dr.format_mac(mac) for mac in async_get_ubus_data(hass).clients}
    return not any(
        connection in connected
        for connection_type, connection in device_entry.connections
        if connection_type == dr.CONNECTION_NETWORK_MAC
    )
