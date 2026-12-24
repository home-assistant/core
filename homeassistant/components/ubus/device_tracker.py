"""Support for OpenWrt (ubus) routers as a device tracker."""

import asyncio
from typing import TYPE_CHECKING, override

import probatio

from homeassistant.components.device_tracker import (
    DOMAIN as DEVICE_TRACKER_DOMAIN,
    PLATFORM_SCHEMA as DEVICE_TRACKER_PLATFORM_SCHEMA,
    AsyncSeeCallback,
    ScannerEntity,
)
from homeassistant.config_entries import SOURCE_IMPORT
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
    split_entity_id,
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
from .coordinator import UbusConfigEntry, async_get_ubus_data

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


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: UbusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the device tracker for a ubus config entry."""
    coordinator = config_entry.runtime_data
    data = async_get_ubus_data(hass)
    entry_id = config_entry.entry_id
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    @callback
    def _is_new_tracker(mac: str) -> bool:
        """Return whether this entry creates the tracker of a connected client."""
        if mac in data.owners:
            return False
        if entity_id := entity_registry.async_get_entity_id(
            DEVICE_TRACKER_DOMAIN, DOMAIN, mac
        ):
            return entity_registry.entities[entity_id].config_entry_id == entry_id
        # A client without a tracker belongs to the first entry which sees it.
        return coordinator.last_update_success and mac in coordinator.data

    @callback
    def _async_update_devices() -> None:
        clients = data.clients
        new_macs = [mac for mac in clients if _is_new_tracker(mac)]
        data.owners.update(dict.fromkeys(new_macs, entry_id))
        if new_macs:
            async_add_entities(
                UbusScannerEntity(hass, entry_id, mac, clients[mac]) for mac in new_macs
            )
        # Rename here, as trackers are disabled by default and get no updates.
        for mac, name in clients.items():
            if (
                name
                and (
                    device_entry := device_registry.async_get_device_by_connection(
                        (dr.CONNECTION_NETWORK_MAC, mac), entry_id
                    )
                )
                and device_entry.name != name
            ):
                device_registry.async_update_device(device_entry.id, name=name)

    @callback
    def _async_device_removed(
        event: Event[dr.EventDeviceRegistryUpdatedData],
    ) -> None:
        """Track a client again if it reconnects after its device was removed."""
        if TYPE_CHECKING:
            assert event.data["action"] == "remove"
        connections = set(event.data["device"]["connections"])
        for mac in [
            mac
            for mac, owner in data.owners.items()
            if owner == entry_id
            and (dr.CONNECTION_NETWORK_MAC, dr.format_mac(mac)) in connections
        ]:
            del data.owners[mac]

    async def _async_take_over() -> None:
        _async_update_devices()

    @callback
    def _async_tracker_removed(
        event: Event[er.EventEntityRegistryUpdatedData],
    ) -> None:
        """Take over a client once a removed entry's tracker left the registry."""
        # Deferred, so the device registry has orphaned the removed entry's
        # devices and restores them for the new tracker.
        config_entry.async_create_task(
            hass, _async_take_over(), "ubus take over clients", eager_start=False
        )

    @callback
    def _is_tracker_removed(event_data: er.EventEntityRegistryUpdatedData) -> bool:
        return (
            event_data["action"] == "remove"
            and split_entity_id(event_data["entity_id"])[0] == DEVICE_TRACKER_DOMAIN
        )

    @callback
    def _is_own_device_removed(event_data: dr.EventDeviceRegistryUpdatedData) -> bool:
        return (
            event_data["action"] == "remove"
            and event_data["device"]["config_entry_id"] == entry_id
        )

    config_entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_CLIENTS_UPDATED, _async_update_devices)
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
            _async_tracker_removed,
            event_filter=_is_tracker_removed,
        )
    )
    _async_update_devices()


class UbusScannerEntity(ScannerEntity):
    """A client of any loaded OpenWrt router, owned by one config entry."""

    _attr_should_poll = False

    def __init__(
        self, hass: HomeAssistant, entry_id: str, mac: str, name: str | None
    ) -> None:
        """Initialize the tracked device."""
        self._data = async_get_ubus_data(hass)
        self._mac = mac
        connection = (dr.CONNECTION_NETWORK_MAC, mac)
        if name:
            self._attr_device_info = dr.DeviceInfo(connections={connection}, name=name)
        elif dr.async_get(hass).async_get_device_by_connection(connection, entry_id):
            # Without a hostname, keep the name of an existing device.
            self._attr_device_info = dr.DeviceInfo(connections={connection})
        else:
            self._attr_device_info = dr.DeviceInfo(connections={connection}, name=mac)

    @override
    async def async_added_to_hass(self) -> None:
        """Follow the updates of every loaded entry."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, SIGNAL_CLIENTS_UPDATED, self.async_write_ha_state
            )
        )

    async def async_update(self) -> None:
        """Refresh every loaded router, as any of them may see the client."""
        await asyncio.gather(
            *(
                coordinator.async_request_refresh()
                for coordinator in self._data.coordinators.values()
            )
        )

    @property
    @override
    def available(self) -> bool:
        """Return whether the client is seen, or every router can be asked."""
        return self._mac in self._data.clients or self._data.complete

    @property
    @override
    def mac_address(self) -> str:
        """Return the MAC address of the device."""
        return self._mac

    @property
    @override
    def is_connected(self) -> bool:
        """Return whether the device is connected to any loaded router."""
        return self._mac in self._data.clients

    @property
    @override
    def hostname(self) -> str | None:
        """Return the hostname of the device."""
        return self._data.clients.get(self._mac)
