"""Support for Freebox devices (Freebox v6 and Freebox mini 4K)."""

from datetime import datetime
from typing import Any, override

from homeassistant.components.device_tracker import ScannerEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DEFAULT_DEVICE_NAME, DEVICE_ICONS
from .router import FreeboxConfigEntry, FreeboxRouter


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FreeboxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up device tracker for Freebox component."""
    router = entry.runtime_data
    tracked: set[str] = set()

    @callback
    def update_router() -> None:
        """Update the values of the router."""
        add_entities(router, async_add_entities, tracked)

    @callback
    def forget_devices(macs: set[str]) -> None:
        """Forget hosts, so they are added again if the Freebox lists them."""
        tracked.difference_update(macs)

    entry.async_on_unload(
        async_dispatcher_connect(hass, router.signal_device_new, update_router)
    )
    entry.async_on_unload(
        async_dispatcher_connect(hass, router.signal_device_removed, forget_devices)
    )

    update_router()


@callback
def add_entities(
    router: FreeboxRouter,
    async_add_entities: AddConfigEntryEntitiesCallback,
    tracked: set[str],
) -> None:
    """Add new tracker entities from the router."""
    new_tracked = []

    for mac, device in router.devices.items():
        if mac in tracked:
            continue

        new_tracked.append(FreeboxDevice(router, device))
        tracked.add(mac)

    async_add_entities(new_tracked, True)


class FreeboxDevice(ScannerEntity):
    """Representation of a Freebox device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, router: FreeboxRouter, device: dict[str, Any]) -> None:
        """Initialize a Freebox device."""
        self._router = router
        self._mac = device["l2ident"]["id"]
        self._manufacturer = device["vendor_name"]
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_NETWORK_MAC, self._mac)},
            name=device["primary_name"].strip() or DEFAULT_DEVICE_NAME,
        )
        self._attr_icon = icon_for_freebox_device(device)
        self._active = False
        self._attr_ip_address: str | None = None
        self._attr_extra_state_attributes: dict[str, Any] = {}

    @callback
    def async_update_state(self) -> None:
        """Update the Freebox device."""
        # A forgotten host's entity is removed with its device, shortly after
        if (device := self._router.devices.get(self._mac)) is None:
            return
        self._active = device["active"]
        if device.get("attrs") is None:
            self._attr_ip_address = ipv4_for_freebox_device(device)
            # device
            self._attr_extra_state_attributes = {
                "last_time_reachable": datetime.fromtimestamp(
                    device["last_time_reachable"]
                ),
                "last_time_activity": datetime.fromtimestamp(device["last_activity"]),
            }
        else:
            # router
            self._attr_extra_state_attributes = device["attrs"]

    @property
    @override
    def available(self) -> bool:
        """Return True if the last update of the Freebox succeeded."""
        return self._router.available and super().available

    @property
    @override
    def mac_address(self) -> str:
        """Return a unique ID."""
        return self._mac

    @property
    @override
    def is_connected(self) -> bool:
        """Return true if the device is connected to the network."""
        return self._active

    @callback
    def async_on_demand_update(self) -> None:
        """Update state."""
        self.async_update_state()
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Register state update callback."""
        self.async_update_state()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                self._router.signal_device_update,
                self.async_on_demand_update,
            )
        )


def icon_for_freebox_device(device: dict[str, Any]) -> str:
    """Return a device icon from its type."""
    return DEVICE_ICONS.get(device["host_type"], "mdi:help-network")


def ipv4_for_freebox_device(device: dict[str, Any]) -> str | None:
    """Return the most relevant IPv4 address for a Freebox device."""
    connectivities = [
        connectivity
        for connectivity in device.get("l3connectivities", [])
        if connectivity.get("af") == "ipv4" and connectivity.get("addr")
    ]
    if not connectivities:
        return None

    return max(
        connectivities,
        key=lambda connectivity: (
            connectivity.get("active", False),
            connectivity.get("last_time_reachable", 0),
        ),
    )["addr"]
