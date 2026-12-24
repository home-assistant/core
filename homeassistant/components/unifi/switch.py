"""Switch platform for UniFi Network integration.

Support for controlling power supply of clients which are powered over Ethernet (POE).
Support for controlling network access of clients selected in option flow.
Support for controlling deep packet inspection (DPI) restriction groups.
Support for controlling WLAN availability.
Support for controlling internet access of networks.
Support for controlling zone based traffic rules.
Support for controlling Policy Engine rules.
"""

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, override

import aiounifi
from aiounifi.interfaces.api_handlers import APIHandler, ItemEvent
from aiounifi.interfaces.clients import Clients
from aiounifi.interfaces.dpi_restriction_groups import DPIRestrictionGroups
from aiounifi.interfaces.firewall_policies import FirewallPolicies
from aiounifi.interfaces.networks import Networks
from aiounifi.interfaces.object_oriented_network_configs import (
    ObjectOrientedNetworkConfigs,
)
from aiounifi.interfaces.outlets import Outlets
from aiounifi.interfaces.port_forwarding import PortForwarding
from aiounifi.interfaces.ports import Ports
from aiounifi.interfaces.traffic_routes import TrafficRoutes
from aiounifi.interfaces.traffic_rules import TrafficRules
from aiounifi.interfaces.wlans import Wlans
from aiounifi.models.api import ApiItem
from aiounifi.models.client import Client, ClientBlockRequest
from aiounifi.models.device import (
    DeviceSetOutletRelayRequest,
    DeviceSetPortEnabledRequest,
)
from aiounifi.models.dpi_restriction_app import DPIRestrictionAppEnableRequest
from aiounifi.models.dpi_restriction_group import DPIRestrictionGroup
from aiounifi.models.event import Event, EventKey
from aiounifi.models.firewall_policy import SCHEDULE_WEEKDAYS, FirewallPolicy
from aiounifi.models.network import Network
from aiounifi.models.object_oriented_network_config import (
    ObjectOrientedNetworkConfig,
    ObjectOrientedNetworkInternetMode,
)
from aiounifi.models.outlet import Outlet
from aiounifi.models.port import Port
from aiounifi.models.port_forward import PortForward, PortForwardEnableRequest
from aiounifi.models.traffic_route import TrafficRoute, TrafficRouteSaveRequest
from aiounifi.models.traffic_rule import TrafficRule, TrafficRuleEnableRequest
from aiounifi.models.wlan import Wlan, WlanEnableRequest

from homeassistant.components.switch import (
    DOMAIN as SWITCH_DOMAIN,
    SwitchDeviceClass,
    SwitchEntity,
    SwitchEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, async_noop, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import UnifiConfigEntry
from .const import ATTR_MANUFACTURER, DOMAIN
from .entity import (
    UnifiEntity,
    UnifiEntityDescription,
    async_client_device_info_fn,
    async_device_available_fn,
    async_device_supported_fn,
    async_firewall_policy_device_info_fn,
    async_firewall_policy_supported_fn,
    async_outlet_device_info_fn,
    async_port_device_info_fn,
    async_port_poe_supported_fn,
    async_save_firewall_policy_schedule,
    async_unifi_network_device_info_fn,
    async_wlan_device_info_fn,
)
from .hub import UnifiHub

PARALLEL_UPDATES = 1

CLIENT_BLOCKED = (EventKey.WIRED_CLIENT_BLOCKED, EventKey.WIRELESS_CLIENT_BLOCKED)
CLIENT_UNBLOCKED = (EventKey.WIRED_CLIENT_UNBLOCKED, EventKey.WIRELESS_CLIENT_UNBLOCKED)


@callback
def async_block_client_allowed_fn(hub: UnifiHub, obj_id: str) -> bool:
    """Check if client is allowed."""
    if obj_id in hub.config.option_supported_clients:
        return True
    return obj_id in hub.config.option_block_clients


@callback
def async_dpi_group_is_on_fn(hub: UnifiHub, dpi_group: DPIRestrictionGroup) -> bool:
    """Calculate if all apps are enabled."""
    api = hub.api
    return all(
        api.dpi_apps[app_id].enabled
        for app_id in dpi_group.dpiapp_ids or []
        if app_id in api.dpi_apps
    )


@callback
def async_dpi_group_device_info_fn(hub: UnifiHub, obj_id: str) -> DeviceInfo:
    """Create device registry entry for DPI group."""
    return DeviceInfo(
        entry_type=DeviceEntryType.SERVICE,
        identifiers={(SWITCH_DOMAIN, f"unifi_controller_{obj_id}")},
        manufacturer=ATTR_MANUFACTURER,
        model="UniFi Network",
        name="UniFi Network",
    )


async def async_block_client_control_fn(
    hub: UnifiHub, obj_id: str, target: bool
) -> None:
    """Control network access of client."""
    await hub.api.request(ClientBlockRequest.create(obj_id, not target))


async def async_dpi_group_control_fn(hub: UnifiHub, obj_id: str, target: bool) -> None:
    """Enable or disable DPI group."""
    dpi_group = hub.api.dpi_groups[obj_id]
    await asyncio.gather(
        *[
            hub.api.request(DPIRestrictionAppEnableRequest.create(app_id, target))
            for app_id in dpi_group.dpiapp_ids or []
        ]
    )


async def async_firewall_policy_control_fn(
    hub: UnifiHub, obj_id: str, target: bool
) -> None:
    """Control firewall policy state."""
    await hub.async_save_firewall_policy(obj_id, enabled=target)


@callback
def async_firewall_policy_schedule_day_is_on_fn(
    day: str, hub: UnifiHub, policy: FirewallPolicy
) -> bool | None:
    """Return whether a firewall policy's schedule includes a day."""
    if (days := policy.schedule_settings.days) is None:
        return None
    return day in days


async def async_firewall_policy_schedule_day_control_fn(
    day: str, hub: UnifiHub, obj_id: str, target: bool
) -> None:
    """Add a day to a firewall policy's schedule, or remove it."""
    await async_save_firewall_policy_schedule(hub, obj_id, set_day=(day, target))


async def async_network_internet_access_control_fn(
    hub: UnifiHub, obj_id: str, target: bool
) -> None:
    """Allow or block internet access of a network."""
    network = hub.api.networks[obj_id]
    await hub.api.networks.save(network, internet_access_enabled=target)


@callback
def async_network_internet_access_supported_fn(hub: UnifiHub, obj_id: str) -> bool:
    """Check if the internet access of a network can be controlled."""
    network = hub.api.networks[obj_id]
    return not network.is_wan and network.internet_access_enabled is not None


async def async_object_oriented_network_config_control_fn(
    hub: UnifiHub, obj_id: str, target: bool
) -> None:
    """Control Policy Engine rule state."""
    config = hub.api.object_oriented_network_configs[obj_id]
    await hub.api.object_oriented_network_configs.save(config, target)


@callback
def async_object_oriented_network_config_supported_fn(
    hub: UnifiHub, obj_id: str
) -> bool:
    """Check if Policy Engine rule can be controlled as a switch."""
    config = hub.api.object_oriented_network_configs[obj_id]
    secure = config.secure
    return (
        secure.available
        and secure.enabled
        and secure.internet is not None
        and secure.internet.mode is ObjectOrientedNetworkInternetMode.TURN_OFF_INTERNET
    )


@callback
def async_outlet_switching_supported_fn(hub: UnifiHub, obj_id: str) -> bool:
    """Determine if an outlet supports switching."""
    return (
        async_device_supported_fn(hub, obj_id)
        and hub.api.outlets[obj_id].has_relay is True
    )


@callback
def async_port_control_supported_fn(hub: UnifiHub, obj_id: str) -> bool:
    """Determine if a port supports switching."""
    port = hub.api.ports[obj_id]
    # Only allow switching for physical ports that exist
    return async_device_supported_fn(hub, obj_id) and port.port_idx is not None


async def async_outlet_control_fn(hub: UnifiHub, obj_id: str, target: bool) -> None:
    """Control outlet relay."""
    mac, _, index = obj_id.partition("_")
    device = hub.api.devices[mac]
    await hub.api.request(
        DeviceSetOutletRelayRequest.create(device, int(index), target)
    )


async def async_poe_port_control_fn(hub: UnifiHub, obj_id: str, target: bool) -> None:
    """Control poe state."""
    mac, _, index = obj_id.partition("_")
    port = hub.api.ports[obj_id]
    on_state = "auto" if port.raw["poe_caps"] != 8 else "passthrough"
    state = on_state if target else "off"
    hub.queue_poe_port_command(mac, int(index), state)


async def async_port_control_fn(hub: UnifiHub, obj_id: str, target: bool) -> None:
    """Control port enabled state."""
    mac, _, index = obj_id.partition("_")
    device = hub.api.devices[mac]
    await hub.api.request(
        DeviceSetPortEnabledRequest.create(device, int(index), target)
    )


async def async_port_forward_control_fn(
    hub: UnifiHub, obj_id: str, target: bool
) -> None:
    """Control port forward state."""
    port_forward = hub.api.port_forwarding[obj_id]
    await hub.api.request(PortForwardEnableRequest.create(port_forward, target))


async def async_traffic_rule_control_fn(
    hub: UnifiHub, obj_id: str, target: bool
) -> None:
    """Control traffic rule state."""
    traffic_rule = hub.api.traffic_rules[obj_id].raw
    await hub.api.request(TrafficRuleEnableRequest.create(traffic_rule, target))


async def async_traffic_route_control_fn(
    hub: UnifiHub, obj_id: str, target: bool
) -> None:
    """Control traffic route state."""
    traffic_route = hub.api.traffic_routes[obj_id].raw
    await hub.api.request(TrafficRouteSaveRequest.create(traffic_route, target))


async def async_wlan_control_fn(hub: UnifiHub, obj_id: str, target: bool) -> None:
    """Control outlet relay."""
    await hub.api.request(WlanEnableRequest.create(obj_id, target))


@dataclass(frozen=True, kw_only=True)
class UnifiSwitchEntityDescription[HandlerT: APIHandler, ApiItemT: ApiItem](
    SwitchEntityDescription, UnifiEntityDescription[HandlerT, ApiItemT]
):
    """Class describing UniFi switch entity."""

    control_fn: Callable[[UnifiHub, str, bool], Coroutine[Any, Any, None]]
    is_on_fn: Callable[[UnifiHub, ApiItemT], bool | None]

    # Optional
    additional_handler_fn: Callable[[aiounifi.Controller], APIHandler] | None = None
    """Provide an additional handler used to calculate the switch state."""
    only_event_for_state_change: bool = False
    """Use only UniFi events to trigger state changes."""


def _schedule_switch_description(
    name: str,
    control_fn: Callable[[UnifiHub, str, bool], Coroutine[Any, Any, None]],
    is_on_fn: Callable[[UnifiHub, FirewallPolicy], bool | None],
) -> UnifiSwitchEntityDescription[FirewallPolicies, FirewallPolicy]:
    """Describe a switch for one setting of a firewall policy's schedule."""
    return UnifiSwitchEntityDescription[FirewallPolicies, FirewallPolicy](
        key=f"Firewall policy schedule {name}",
        translation_key=f"firewall_policy_schedule_{name}",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        api_handler_fn=lambda api: api.firewall_policies,
        control_fn=control_fn,
        device_info_fn=async_firewall_policy_device_info_fn,
        is_on_fn=is_on_fn,
        object_fn=lambda api, obj_id: api.firewall_policies[obj_id],
        supported_fn=async_firewall_policy_supported_fn,
        unique_id_fn=lambda hub, obj_id: f"firewall_policy_schedule_{name}-{obj_id}",
    )


ENTITY_DESCRIPTIONS: tuple[UnifiSwitchEntityDescription, ...] = (
    UnifiSwitchEntityDescription[Clients, Client](
        key="Block client",
        translation_key="block_client",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        allowed_fn=async_block_client_allowed_fn,
        api_handler_fn=lambda api: api.clients,
        control_fn=async_block_client_control_fn,
        device_info_fn=async_client_device_info_fn,
        event_is_on=set(CLIENT_UNBLOCKED),
        event_to_subscribe=CLIENT_BLOCKED + CLIENT_UNBLOCKED,
        is_on_fn=lambda hub, client: not client.blocked,
        object_fn=lambda api, obj_id: api.clients[obj_id],
        only_event_for_state_change=True,
        unique_id_fn=lambda hub, obj_id: f"block-{obj_id}",
    ),
    UnifiSwitchEntityDescription[DPIRestrictionGroups, DPIRestrictionGroup](
        key="DPI restriction",
        entity_category=EntityCategory.CONFIG,
        allowed_fn=lambda hub, obj_id: hub.config.option_dpi_restrictions,
        api_handler_fn=lambda api: api.dpi_groups,
        control_fn=async_dpi_group_control_fn,
        additional_handler_fn=lambda api: api.dpi_apps,
        device_info_fn=async_dpi_group_device_info_fn,
        is_on_fn=async_dpi_group_is_on_fn,
        name_fn=lambda group: group.name,
        object_fn=lambda api, obj_id: api.dpi_groups[obj_id],
        supported_fn=lambda hub, obj_id: bool(hub.api.dpi_groups[obj_id].dpiapp_ids),
        unique_id_fn=lambda hub, obj_id: obj_id,
    ),
    UnifiSwitchEntityDescription[FirewallPolicies, FirewallPolicy](
        key="Firewall policy control",
        name=None,
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        api_handler_fn=lambda api: api.firewall_policies,
        control_fn=async_firewall_policy_control_fn,
        device_info_fn=async_firewall_policy_device_info_fn,
        is_on_fn=lambda hub, firewall_policy: firewall_policy.enabled,
        object_fn=lambda api, obj_id: api.firewall_policies[obj_id],
        unique_id_fn=lambda hub, obj_id: f"firewall_policy-{obj_id}",
        supported_fn=async_firewall_policy_supported_fn,
    ),
    UnifiSwitchEntityDescription[Networks, Network](
        key="Network internet access",
        translation_key="network_internet_access",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        api_handler_fn=lambda api: api.networks,
        control_fn=async_network_internet_access_control_fn,
        device_info_fn=async_unifi_network_device_info_fn,
        is_on_fn=lambda hub, network: network.internet_access_enabled,
        object_fn=lambda api, obj_id: api.networks[obj_id],
        supported_fn=async_network_internet_access_supported_fn,
        translation_placeholders_fn=lambda network: {
            "network": network.name or network.id
        },
        unique_id_fn=lambda hub, obj_id: f"network_internet_access-{obj_id}",
    ),
    UnifiSwitchEntityDescription[
        ObjectOrientedNetworkConfigs, ObjectOrientedNetworkConfig
    ](
        key="Policy Engine rule control",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        api_handler_fn=lambda api: api.object_oriented_network_configs,
        control_fn=async_object_oriented_network_config_control_fn,
        device_info_fn=async_unifi_network_device_info_fn,
        is_on_fn=lambda hub, config: config.enabled,
        name_fn=lambda config: config.name,
        object_fn=lambda api, obj_id: api.object_oriented_network_configs[obj_id],
        supported_fn=async_object_oriented_network_config_supported_fn,
        unique_id_fn=lambda hub, obj_id: f"object_oriented_network_config-{obj_id}",
    ),
    UnifiSwitchEntityDescription[Outlets, Outlet](
        key="Outlet control",
        device_class=SwitchDeviceClass.OUTLET,
        api_handler_fn=lambda api: api.outlets,
        available_fn=async_device_available_fn,
        control_fn=async_outlet_control_fn,
        device_info_fn=async_outlet_device_info_fn,
        is_on_fn=lambda hub, outlet: outlet.relay_state,
        object_fn=lambda api, obj_id: api.outlets[obj_id],
        supported_fn=async_outlet_switching_supported_fn,
        unique_id_fn=lambda hub, obj_id: f"outlet-{obj_id}",
    ),
    UnifiSwitchEntityDescription[PortForwarding, PortForward](
        key="Port forward control",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        api_handler_fn=lambda api: api.port_forwarding,
        control_fn=async_port_forward_control_fn,
        device_info_fn=async_unifi_network_device_info_fn,
        is_on_fn=lambda hub, port_forward: port_forward.enabled,
        name_fn=lambda port_forward: f"{port_forward.name}",
        object_fn=lambda api, obj_id: api.port_forwarding[obj_id],
        unique_id_fn=lambda hub, obj_id: f"port_forward-{obj_id}",
    ),
    UnifiSwitchEntityDescription[TrafficRules, TrafficRule](
        key="Traffic rule control",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        api_handler_fn=lambda api: api.traffic_rules,
        control_fn=async_traffic_rule_control_fn,
        device_info_fn=async_unifi_network_device_info_fn,
        is_on_fn=lambda hub, traffic_rule: traffic_rule.enabled,
        name_fn=lambda traffic_rule: traffic_rule.description,
        object_fn=lambda api, obj_id: api.traffic_rules[obj_id],
        unique_id_fn=lambda hub, obj_id: f"traffic_rule-{obj_id}",
    ),
    UnifiSwitchEntityDescription[TrafficRoutes, TrafficRoute](
        key="Traffic route control",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        api_handler_fn=lambda api: api.traffic_routes,
        control_fn=async_traffic_route_control_fn,
        device_info_fn=async_unifi_network_device_info_fn,
        is_on_fn=lambda hub, traffic_route: traffic_route.enabled,
        name_fn=lambda traffic_route: traffic_route.description,
        object_fn=lambda api, obj_id: api.traffic_routes[obj_id],
        unique_id_fn=lambda hub, obj_id: f"traffic_route-{obj_id}",
    ),
    UnifiSwitchEntityDescription[Ports, Port](
        key="PoE port control",
        translation_key="poe_port_control",
        device_class=SwitchDeviceClass.OUTLET,
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        api_handler_fn=lambda api: api.ports,
        available_fn=async_device_available_fn,
        control_fn=async_poe_port_control_fn,
        device_info_fn=async_port_device_info_fn,
        is_on_fn=lambda hub, port: port.poe_mode != "off",
        object_fn=lambda api, obj_id: api.ports[obj_id],
        supported_fn=async_port_poe_supported_fn,
        unique_id_fn=lambda hub, obj_id: f"poe-{obj_id}",
    ),
    UnifiSwitchEntityDescription[Ports, Port](
        key="Port control",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        api_handler_fn=lambda api: api.ports,
        available_fn=async_device_available_fn,
        control_fn=async_port_control_fn,
        device_info_fn=async_port_device_info_fn,
        is_on_fn=lambda hub, port: bool(port.enabled),
        object_fn=lambda api, obj_id: api.ports[obj_id],
        supported_fn=async_port_control_supported_fn,
        unique_id_fn=lambda hub, obj_id: f"port-{obj_id}",
    ),
    UnifiSwitchEntityDescription[Wlans, Wlan](
        key="WLAN control",
        translation_key="wlan_control",
        device_class=SwitchDeviceClass.SWITCH,
        entity_category=EntityCategory.CONFIG,
        api_handler_fn=lambda api: api.wlans,
        control_fn=async_wlan_control_fn,
        device_info_fn=async_wlan_device_info_fn,
        is_on_fn=lambda hub, wlan: wlan.enabled,
        object_fn=lambda api, obj_id: api.wlans[obj_id],
        unique_id_fn=lambda hub, obj_id: f"wlan-{obj_id}",
    ),
    _schedule_switch_description(
        "all_day",
        lambda hub, obj_id, target: async_save_firewall_policy_schedule(
            hub, obj_id, all_day=target
        ),
        lambda hub, policy: policy.schedule_settings.all_day,
    ),
    *(
        _schedule_switch_description(
            f"day_{day}",
            partial(async_firewall_policy_schedule_day_control_fn, day),
            partial(async_firewall_policy_schedule_day_is_on_fn, day),
        )
        for day in SCHEDULE_WEEKDAYS
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: UnifiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up switches for UniFi Network integration."""
    config_entry.runtime_data.entity_loader.register_platform(
        async_add_entities,
        UnifiSwitchEntity,
        ENTITY_DESCRIPTIONS,
        requires_admin=True,
    )


class UnifiSwitchEntity[HandlerT: APIHandler, ApiItemT: ApiItem](
    UnifiEntity[HandlerT, ApiItemT], SwitchEntity
):
    """Base representation of a UniFi switch."""

    entity_description: UnifiSwitchEntityDescription[HandlerT, ApiItemT]

    @callback
    @override
    def async_initiate_state(self) -> None:
        """Initiate entity state."""
        self.async_update_state(ItemEvent.ADDED, self._obj_id, first_update=True)

    @override
    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on switch."""
        try:
            await self.entity_description.control_fn(self.hub, self._obj_id, True)
        except aiounifi.AiounifiException as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="action_request_failed",
            ) from err
        await self.async_refresh_after_control()

    @override
    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off switch."""
        try:
            await self.entity_description.control_fn(self.hub, self._obj_id, False)
        except aiounifi.AiounifiException as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="action_request_failed",
            ) from err
        await self.async_refresh_after_control()

    @callback
    @override
    def async_update_state(
        self, event: ItemEvent, obj_id: str, first_update: bool = False
    ) -> None:
        """Update entity state.

        Update attr_is_on.
        """
        if not first_update and self.entity_description.only_event_for_state_change:
            return

        description = self.entity_description
        obj = self.get_object()
        if (is_on := description.is_on_fn(self.hub, obj)) != self.is_on:
            self._attr_is_on = is_on

    @callback
    @override
    def async_event_callback(self, event: Event) -> None:
        """Event subscription callback."""
        if event.mac != self._obj_id:
            return

        description = self.entity_description
        if TYPE_CHECKING:
            assert description.event_to_subscribe is not None
            assert description.event_is_on is not None

        if event.key in description.event_to_subscribe:
            self._attr_is_on = event.key in description.event_is_on
        self._attr_available = description.available_fn(self.hub, self._obj_id)
        self.async_write_ha_state()

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        await super().async_added_to_hass()

        if self.entity_description.additional_handler_fn is not None:
            handler = self.entity_description.additional_handler_fn(self.api)
            self.async_on_remove(
                handler.subscribe(self.async_signalling_callback, ItemEvent.CHANGED)
            )
            self.async_on_remove(
                self.hub.entity_loader.get_data_update_coordinator(
                    handler
                ).async_add_listener(async_noop)
            )
