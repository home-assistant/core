"""Support for OpenWrt (ubus) routers as a device tracker."""

from functools import partial
from typing import TYPE_CHECKING, override

import probatio

from homeassistant.components.device_tracker import (
    DOMAIN as DEVICE_TRACKER_DOMAIN,
    PLATFORM_SCHEMA as DEVICE_TRACKER_PLATFORM_SCHEMA,
    AsyncSeeCallback,
    ScannerEntity,
)
from homeassistant.config_entries import SOURCE_IMPORT, ConfigEntryState
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_SSL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
from homeassistant.core import (
    DOMAIN as HOMEASSISTANT_DOMAIN,
    Event,
    HomeAssistant,
    callback,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from .const import (
    CONF_DHCP_SOFTWARE,
    DEFAULT_DHCP_SOFTWARE,
    DEFAULT_SSL,
    DEFAULT_VERIFY_SSL,
    DHCP_SOFTWARES,
    DOMAIN,
    SIGNAL_CLIENTS_UPDATED,
)
from .coordinator import ClientPresence, UbusConfigEntry, UbusDataUpdateCoordinator
from .hub import _async_trackers_for_entry

PLATFORM_SCHEMA = DEVICE_TRACKER_PLATFORM_SCHEMA.extend(
    {
        probatio.Required(CONF_HOST): cv.string,
        probatio.Required(probatio.Secret(CONF_PASSWORD)): cv.string,
        probatio.Required(CONF_USERNAME): cv.string,
        probatio.Optional(CONF_SSL, default=DEFAULT_SSL): cv.boolean,
        probatio.Optional(CONF_VERIFY_SSL, default=DEFAULT_VERIFY_SSL): cv.boolean,
        probatio.Optional(
            CONF_DHCP_SOFTWARE, default=DEFAULT_DHCP_SOFTWARE
        ): probatio.In(DHCP_SOFTWARES),
    }
)


async def async_setup_scanner(
    hass: HomeAssistant,
    config: ConfigType,
    async_see: AsyncSeeCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> bool:
    """Import the legacy YAML device tracker into a config entry."""
    import_data = {
        CONF_HOST: config[CONF_HOST],
        CONF_USERNAME: config[CONF_USERNAME],
        CONF_PASSWORD: config[CONF_PASSWORD],
        CONF_SSL: config[CONF_SSL],
        CONF_VERIFY_SSL: config[CONF_VERIFY_SSL],
        CONF_DHCP_SOFTWARE: config[CONF_DHCP_SOFTWARE],
    }
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_IMPORT}, data=import_data
    )

    if result["type"] is FlowResultType.ABORT and result["reason"] in (
        "cannot_connect",
        "invalid_auth",
    ):
        ir.async_create_issue(
            hass,
            DOMAIN,
            f"yaml_import_{result['reason']}",
            is_fixable=False,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.ERROR,
            translation_key=f"yaml_import_{result['reason']}",
            translation_placeholders={"host": config[CONF_HOST]},
        )
        return False

    ir.async_create_issue(
        hass,
        HOMEASSISTANT_DOMAIN,
        f"deprecated_yaml_{DOMAIN}",
        breaks_in_ha_version="2027.5.0",
        is_fixable=False,
        issue_domain=DOMAIN,
        severity=ir.IssueSeverity.WARNING,
        translation_key="deprecated_yaml",
        translation_placeholders={
            "domain": DOMAIN,
            "integration_title": "OpenWrt (ubus)",
        },
    )
    return True


@callback
def _async_rename_devices(
    coordinator: UbusDataUpdateCoordinator,
    device_registry: dr.DeviceRegistry,
    config_entry_id: str,
    changed: set[str] | None,
) -> None:
    """Rename devices when a client hostname is seen.

    Rename here, as trackers are disabled by default and get no updates.
    A scoped signal names the clients whose hostname can have changed;
    the rest are left alone.
    """
    presence = coordinator.data_or_none
    if presence is None:
        return
    macs: set[str] | ClientPresence
    if changed is not None:
        macs = {mac for mac in presence if mac in changed}
    else:
        macs = presence
    for mac in macs:
        if not presence.has_reportable_stamp(mac, coordinator.consider_home()):
            continue
        if (
            (hostname := presence.known_hostname(mac))
            and (
                device_entry := device_registry.async_get_device_by_connection(
                    (dr.CONNECTION_NETWORK_MAC, mac), config_entry_id
                )
            )
            and device_entry.name != hostname
        ):
            device_registry.async_update_device(device_entry.id, name=hostname)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: UbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the device tracker for the ubus hub."""
    tracked: set[str] = set()

    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    coordinator: UbusDataUpdateCoordinator = config_entry.runtime_data

    @callback
    def _async_update_devices(changed: set[str] | None) -> None:
        # Registry removal events of this entry's own devices and entities
        # still fire while it unloads, which would re-discover its own
        # clients: stay out of the way.
        if config_entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS:
            return
        # A scoped signal names the clients whose presence changed; a new
        # tracker can only be needed for one of them, so the registry
        # scan runs only when one of them is not tracked yet.
        if changed is not None and not (
            {mac.lower() for mac in changed} - {mac.lower() for mac in tracked}
        ):
            return
        # A failed poll sees nothing new, and neither does an expired
        # sighting: a deleted tracker must not be resurrected from a view
        # the keep-home window no longer counts.
        presence = coordinator.data_or_none
        seen = (
            presence.reportable_macs(coordinator.consider_home())
            if presence is not None
            else set()
        )
        # Trackers this entry holds in the registry must stay live even
        # when no router sees their client, as a restored registry entry
        # cannot report the absence on its own.
        owned = {
            registry_entry.unique_id
            for registry_entry in _async_trackers_for_entry(
                entity_registry, config_entry.entry_id
            )
        }
        owned_normalized = {mac.lower() for mac in owned}
        new_macs = [
            mac
            for mac in seen | owned
            if mac not in tracked
            and (
                mac in owned
                or (
                    mac.lower() not in owned_normalized
                    and entity_registry.async_get_entity_id(
                        DEVICE_TRACKER_DOMAIN, DOMAIN, mac
                    )
                    is None
                )
            )
        ]
        tracked.update(new_macs)
        if new_macs:
            async_add_entities(
                UbusScannerEntity(hass, config_entry, mac) for mac in new_macs
            )

    @callback
    def _async_device_removed(
        event: Event[dr.EventDeviceRegistryUpdatedData],
    ) -> None:
        """Track a client again if it reconnects after its device was removed."""
        if TYPE_CHECKING:
            assert event.data["action"] == "remove"
        connections = set(event.data["device"]["connections"])
        removed = {
            mac
            for mac in tracked
            if (dr.CONNECTION_NETWORK_MAC, dr.format_mac(mac)) in connections
        }
        tracked.difference_update(removed)

    @callback
    def _is_own_device_removed(event_data: dr.EventDeviceRegistryUpdatedData) -> bool:
        return (
            event_data["action"] == "remove"
            and event_data["device"]["config_entry_id"] == config_entry.entry_id
        )

    @callback
    def _is_entity_removed(event_data: er.EventEntityRegistryUpdatedData) -> bool:
        return event_data["action"] == "remove"

    @callback
    def _async_entity_removed(
        event: Event[er.EventEntityRegistryUpdatedData],
    ) -> None:
        """Track a client again when its tracker registry entry is removed."""
        if TYPE_CHECKING:
            assert event.data["action"] == "remove"
        entity_id = event.data["entity_id"]
        # A client another entry's unique id keeps untracked never entered
        # this set; the presence view widens the candidates to the MACs
        # whose slot this removal may have released.
        candidates = set(tracked)
        presence = coordinator.data_or_none
        if presence is not None:
            candidates |= presence.reportable_macs(coordinator.consider_home())
        matched: str | None = None
        own = False
        for mac in candidates:
            # The tombstone keeps the unique id's stored case: lowercase
            # after normalization re-pointed the entity, raw case before.
            deleted = entity_registry.deleted_entities.get(
                (DEVICE_TRACKER_DOMAIN, DOMAIN, mac)
            ) or entity_registry.deleted_entities.get(
                (DEVICE_TRACKER_DOMAIN, DOMAIN, mac.lower())
            )
            if deleted is not None and deleted.entity_id == entity_id:
                matched = mac
                own = deleted.config_entry_id == config_entry.entry_id
                break
        if matched is None:
            return
        if own:
            # Normalization can re-point the entity after a scan adopted
            # its raw-case unique id, leaving both cases in the set.
            for tracked_mac in list(tracked):
                if tracked_mac.lower() == matched.lower():
                    tracked.discard(tracked_mac)
        # Defer rediscovery until the old entity's removal has released its
        # entity ID; otherwise the recreated tracker gets a suffixed one.
        hass.loop.call_soon(partial(_async_update_devices, None))

    @callback
    def _async_entity_restored(
        event: Event[er.EventEntityRegistryUpdatedData],
    ) -> None:
        """Adopt a tracker restored to the registry right away.

        The presence signals only reach clients whose sighting changed,
        so a restored tracker for an unseen client would otherwise wait
        for the client's next sighting to be adopted.
        """
        registry_entry = entity_registry.async_get(event.data["entity_id"])
        if (
            registry_entry is None
            or registry_entry.domain != DEVICE_TRACKER_DOMAIN
            or registry_entry.platform != DOMAIN
            or registry_entry.config_entry_id != config_entry.entry_id
            or registry_entry.unique_id is None
            or registry_entry.unique_id.lower() in {mac.lower() for mac in tracked}
        ):
            return
        hass.loop.call_soon(partial(_async_update_devices, None))

    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            SIGNAL_CLIENTS_UPDATED,
            _async_update_devices,
        )
    )
    config_entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            SIGNAL_CLIENTS_UPDATED,
            partial(
                _async_rename_devices,
                coordinator,
                device_registry,
                config_entry.entry_id,
            ),
        )
    )
    config_entry.async_on_unload(
        hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            _async_entity_restored,
        )
    )
    config_entry.async_on_unload(
        hass.bus.async_listen(
            dr.EVENT_DEVICE_REGISTRY_UPDATED,
            _async_device_removed,
            event_filter=_is_own_device_removed,
        )
    )
    config_entry.async_on_unload(
        hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            _async_entity_removed,
            event_filter=_is_entity_removed,
        )
    )
    _async_update_devices(None)
    _async_rename_devices(coordinator, device_registry, config_entry.entry_id, None)


class UbusScannerEntity(ScannerEntity):
    """Representation of a device connected to an OpenWrt router."""

    # The state is driven by the hub's coordinator, not by per-entity
    # polling; manual refreshes go through async_update.
    _attr_should_poll = False

    def __init__(
        self, hass: HomeAssistant, config_entry: UbusConfigEntry, mac: str
    ) -> None:
        """Initialize the tracked device."""
        super().__init__()
        self._config_entry = config_entry
        self._mac = mac
        connection = (dr.CONNECTION_NETWORK_MAC, mac)
        coordinator: UbusDataUpdateCoordinator = config_entry.runtime_data
        presence = coordinator.data_or_none
        hostname = presence.known_hostname(mac) if presence is not None else None
        if hostname:
            self._attr_device_info = dr.DeviceInfo(
                connections={connection}, name=hostname
            )
        elif dr.async_get(hass).async_get_device_by_connection(
            connection, config_entry.entry_id
        ):
            # Without a hostname, keep the name of an existing device.
            self._attr_device_info = dr.DeviceInfo(connections={connection})
        else:
            self._attr_device_info = dr.DeviceInfo(connections={connection}, name=mac)

    @property
    @override
    def mac_address(self) -> str:
        """Return the MAC address of the device."""
        return self._mac

    @property
    @override
    def is_connected(self) -> bool:
        """Return whether the device is connected to any ubus router."""
        coordinator: UbusDataUpdateCoordinator = self._config_entry.runtime_data
        presence = coordinator.data_or_none
        return presence is not None and presence.has_reportable_stamp(
            self._mac, coordinator.consider_home()
        )

    @property
    @override
    def hostname(self) -> str | None:
        """Return the hostname of the device."""
        coordinator: UbusDataUpdateCoordinator = self._config_entry.runtime_data
        presence = coordinator.data_or_none
        if presence is None or not presence.has_reportable_stamp(
            self._mac, coordinator.consider_home()
        ):
            return None
        return presence.known_hostname(self._mac)

    @property
    @override
    def available(self) -> bool:
        """Return whether the device's state is grounded on a reachable router."""
        coordinator: UbusDataUpdateCoordinator = self._config_entry.runtime_data
        presence = coordinator.data_or_none
        return (
            super().available
            and presence is not None
            and (
                presence.has_reportable_stamp(self._mac, coordinator.consider_home())
                or presence.known_away(self._mac)
            )
        )

    @property
    @override
    def extra_state_attributes(self) -> dict[str, str] | None:
        """Return the source attribute identifying the reporting router."""
        coordinator: UbusDataUpdateCoordinator = self._config_entry.runtime_data
        presence = coordinator.data_or_none
        if presence is None:
            return None
        if (
            stamp := presence.latest_stamp(self._mac, coordinator.consider_home())
        ) is None:
            return None
        subentry = self._config_entry.subentries.get(stamp[0])
        if subentry is None:
            # The reporter's subentry may be removed before the next tick
            # drops its stamp.
            return None
        return {"source": subentry.data[CONF_HOST]}

    async def async_update(self) -> None:
        """Refresh the router client lists on request, and wait for the results.

        A blocking caller — an automation's update_entity — reads the
        presence right after the call, so the manual refresh waits for
        its round of polls to settle; the interval tick stays
        nonblocking, publishing as the routers stand.
        """
        coordinator: UbusDataUpdateCoordinator = self._config_entry.runtime_data
        # The debounced request would return at once inside the
        # cooldown, leaving the wait on the previous round; the
        # queue's per-host dedup still shares overlapping bursts.
        await coordinator.async_refresh()
        await coordinator.async_wait_for_router_polls()

    @override
    async def async_added_to_hass(self) -> None:
        """Subscribe to client list updates from the routers."""
        await super().async_added_to_hass()
        coordinator: UbusDataUpdateCoordinator = self._config_entry.runtime_data
        coordinator.track_client(self._mac)
        self.async_on_remove(partial(coordinator.untrack_client, self._mac))
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_CLIENTS_UPDATED, self._async_clients_updated
            )
        )

    @callback
    def _async_clients_updated(self, changed: set[str] | None) -> None:
        """Write the state when this client's presence changed."""
        # A scoped signal names the changed clients; this tracker's
        # presence is unchanged, so its state is left as is.
        if changed is not None and self._mac.lower() not in changed:
            return
        self.async_write_ha_state()
