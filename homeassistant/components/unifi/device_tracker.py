"""Track both clients and devices using UniFi Network."""

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import Any, override

import aiounifi
from aiounifi.interfaces.api_handlers import APIHandler, ItemEvent
from aiounifi.interfaces.clients import Clients
from aiounifi.interfaces.devices import Devices
from aiounifi.models.api import ApiItem
from aiounifi.models.client import Client
from aiounifi.models.device import Device
from aiounifi.models.event import Event, EventKey
from propcache.api import cached_property

from homeassistant.components.device_tracker import (
    ScannerEntity,
    ScannerEntityDescription,
)
from homeassistant.core import Event as core_Event, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import UnifiConfigEntry
from .const import DEFAULT_DETECTION_TIME
from .entity import (
    UnifiEntity,
    UnifiEntityDescription,
    async_client_device_info_fn,
    async_client_ssid_allowed_fn,
    async_device_available_fn,
    async_device_device_info_fn,
    async_device_supported_fn,
    is_locally_administered_mac,
)
from .hub import UnifiHub

LOGGER = logging.getLogger(__name__)
PARALLEL_UPDATES = 0

CLIENT_TRACKER = "client"
DEVICE_TRACKER = "device"

CLIENT_CONNECTED_ATTRIBUTES = [
    "_is_guest_by_uap",
    "ap_mac",
    "authorized",
    "essid",
    "ip",
    "is_11r",
    "is_guest",
    "note",
    "qos_policy_applied",
    "radio",
    "radio_proto",
    "vlan",
]

CLIENT_STATIC_ATTRIBUTES = [
    "mac",
    "name",
    "oui",
]


CLIENT_CONNECTED_ALL_ATTRIBUTES = CLIENT_CONNECTED_ATTRIBUTES + CLIENT_STATIC_ATTRIBUTES

WIRED_CONNECTION = (EventKey.WIRED_CLIENT_CONNECTED,)
WIRED_DISCONNECTION = (EventKey.WIRED_CLIENT_DISCONNECTED,)
WIRELESS_CONNECTION = (
    EventKey.WIRELESS_CLIENT_CONNECTED,
    EventKey.WIRELESS_CLIENT_ROAM,
    EventKey.WIRELESS_CLIENT_ROAM_RADIO,
    EventKey.WIRELESS_GUEST_CONNECTED,
    EventKey.WIRELESS_GUEST_ROAM,
    EventKey.WIRELESS_GUEST_ROAM_RADIO,
)
WIRELESS_DISCONNECTION = (
    EventKey.WIRELESS_CLIENT_DISCONNECTED,
    EventKey.WIRELESS_GUEST_DISCONNECTED,
)


@callback
def async_client_allowed_fn(hub: UnifiHub, obj_id: str) -> bool:
    """Check if client is allowed."""
    if not async_client_ssid_allowed_fn(hub, obj_id):
        return False

    if obj_id in hub.config.option_supported_clients:
        return True

    if not hub.config.option_track_clients:
        return False

    client = hub.api.clients[obj_id]

    if (
        hub.config.option_ignore_local_mac
        and not client.is_wired
        and is_locally_administered_mac(client.mac)
    ):
        return False

    if client.mac not in hub.entity_loader.wireless_clients:
        if not hub.config.option_track_wired_clients:
            return False

    return True


@callback
def async_client_is_connected_fn(hub: UnifiHub, obj_id: str) -> bool:
    """Check whether the client is eligible for presence tracking."""
    client = hub.api.clients[obj_id]

    if hub.entity_loader.wireless_clients.is_wireless(client) and client.is_wired:
        if not hub.config.option_ignore_wired_bug:
            return False  # Wired bug in action

    if not client.is_wired and not client.access_point_mac:
        # Wireless client is not associated with an access point. UniFi Network
        # can keep refreshing last_seen of such clients after they have left.
        return False

    if (
        not client.is_wired
        and client.essid
        and hub.config.option_ssid_filter
        and client.essid not in hub.config.option_ssid_filter
    ):
        return False

    return True


@callback
def async_device_heartbeat_timedelta_fn(hub: UnifiHub, obj_id: str) -> timedelta:
    """Check if device object is disabled."""
    device = hub.api.devices[obj_id]
    return timedelta(seconds=device.next_interval + 60)


@dataclass(frozen=True, kw_only=True)
class UnifiTrackerEntityDescription[HandlerT: APIHandler, ApiItemT: ApiItem](
    UnifiEntityDescription[HandlerT, ApiItemT], ScannerEntityDescription
):
    """Class describing UniFi device tracker entity."""

    heartbeat_start_fn: Callable[[UnifiHub, str], datetime]
    heartbeat_timedelta_fn: Callable[[UnifiHub, str], timedelta]
    ip_address_fn: Callable[[aiounifi.Controller, str], str | None]
    is_connected_fn: Callable[[UnifiHub, str], bool]
    hostname_fn: Callable[[aiounifi.Controller, str], str | None]


ENTITY_DESCRIPTIONS: tuple[UnifiTrackerEntityDescription, ...] = (
    UnifiTrackerEntityDescription[Clients, Client](
        key="Client device scanner",
        allowed_fn=async_client_allowed_fn,
        entity_registry_enabled_default=False,
        api_handler_fn=lambda api: api.clients,
        device_info_fn=async_client_device_info_fn,
        event_is_on=set(WIRED_CONNECTION + WIRELESS_CONNECTION),
        event_to_subscribe=(
            WIRED_CONNECTION
            + WIRED_DISCONNECTION
            + WIRELESS_CONNECTION
            + WIRELESS_DISCONNECTION
        ),
        heartbeat_start_fn=lambda hub, obj_id: dt_util.utc_from_timestamp(
            hub.api.clients[obj_id].last_seen or 0
        ),
        heartbeat_timedelta_fn=lambda hub, _: hub.config.option_detection_time,
        is_connected_fn=async_client_is_connected_fn,
        object_fn=lambda api, obj_id: api.clients[obj_id],
        unique_id_fn=lambda hub, obj_id: f"{hub.site}-{obj_id}",
        ip_address_fn=lambda api, obj_id: api.clients[obj_id].ip,
        hostname_fn=lambda api, obj_id: api.clients[obj_id].hostname,
    ),
    UnifiTrackerEntityDescription[Devices, Device](
        key="Device scanner",
        allowed_fn=lambda hub, obj_id: hub.config.option_track_devices,
        api_handler_fn=lambda api: api.devices,
        available_fn=async_device_available_fn,
        device_info_fn=async_device_device_info_fn,
        heartbeat_start_fn=lambda hub, obj_id: dt_util.utcnow(),
        heartbeat_timedelta_fn=async_device_heartbeat_timedelta_fn,
        is_connected_fn=lambda hub, obj_id: hub.api.devices[obj_id].state == 1,
        object_fn=lambda api, obj_id: api.devices[obj_id],
        supported_fn=async_device_supported_fn,
        unique_id_fn=lambda hub, obj_id: obj_id,
        ip_address_fn=lambda api, obj_id: api.devices[obj_id].ip,
        hostname_fn=lambda api, obj_id: None,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: UnifiConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up device tracker for UniFi Network integration."""
    if config_entry.runtime_data.config.uses_api_key:
        return  # Not available through the Network Integration API
    config_entry.runtime_data.entity_loader.register_platform(
        async_add_entities, UnifiScannerEntity, ENTITY_DESCRIPTIONS
    )


class UnifiScannerEntity[HandlerT: APIHandler, ApiItemT: ApiItem](
    UnifiEntity[HandlerT, ApiItemT], ScannerEntity
):
    """Representation of a UniFi scanner."""

    entity_description: UnifiTrackerEntityDescription

    _event_is_on: set[EventKey]
    _ignore_events: bool
    _connected_by_event = False
    _is_connected: bool
    _future_sightings: deque[datetime] | None = None
    _first_evicted_sighting: datetime | None = None
    _latest_sighting: datetime | None = None

    @callback
    @override
    def async_initiate_state(self) -> None:
        """Initiate entity state.

        Initiate is_connected.
        """
        description = self.entity_description
        # ScannerEntity disables trackers by default, which hides the description
        self._attr_entity_registry_enabled_default = (
            description.entity_registry_enabled_default
        )
        self._event_is_on = description.event_is_on or set()
        self._ignore_events = False
        self._is_connected = False
        if description.is_connected_fn(self.hub, self._obj_id):
            self._update_heartbeat()

    def _update_heartbeat(self) -> None:
        """Schedule expiry from the last sighting, not the client data refresh."""
        description = self.entity_description
        start = description.heartbeat_start_fn(self.hub, self._obj_id)
        now = dt_util.utcnow()
        # Keep capped timestamps separate so a corrected clock can advance
        # presence without accepting replays when local time catches up.
        future = self._future_sightings
        if start > now:
            if future is None:
                # Bound replay history to one default window of per-second sightings.
                future = self._future_sightings = deque(maxlen=DEFAULT_DETECTION_TIME)
            if not future or start > future[-1]:
                # Treat evicted timestamps as a range rather than allowing an
                # old record to revive the client once local time catches up.
                if (
                    len(future) == future.maxlen
                    and self._first_evicted_sighting is None
                ):
                    self._first_evicted_sighting = future[0]
                future.append(start)
                self._latest_sighting = now
        elif self._latest_sighting is None or start > self._latest_sighting:
            first_evicted = self._first_evicted_sighting
            if not future or (
                start not in future
                and (first_evicted is None or not first_evicted <= start < future[0])
            ):
                self._latest_sighting = start

        assert self._latest_sighting is not None
        start = self._latest_sighting
        # Future sightings were added in order. Older ones are now stale anyway.
        while future and future[0] <= start:
            future.popleft()
            self._first_evicted_sighting = None

        expires = start + description.heartbeat_timedelta_fn(self.hub, self._obj_id)
        self._is_connected = expires >= now
        if self._is_connected:
            self.hub.update_heartbeat(self.unique_id, expires)
        else:
            self.hub.remove_heartbeat(self.unique_id)

    @property
    @override
    def is_connected(self) -> bool:
        """Return true if the device is connected to the network."""
        return self._is_connected

    @property
    @override
    def hostname(self) -> str | None:
        """Return hostname of the device."""
        return self.entity_description.hostname_fn(self.api, self._obj_id)

    @property
    @override
    def ip_address(self) -> str | None:
        """Return the primary ip address of the device."""
        return self.entity_description.ip_address_fn(self.api, self._obj_id)

    @cached_property
    @override
    def mac_address(self) -> str:
        """Return the mac address of the device."""
        return self._obj_id

    @cached_property
    @override
    def unique_id(self) -> str:
        """Return a unique ID."""
        return self._attr_unique_id

    @callback
    def _make_disconnected(self, *_: core_Event) -> None:
        """No heart beat by device."""
        self._is_connected = False
        self.async_write_ha_state()

    @callback
    @override
    def async_update_state(self, event: ItemEvent, obj_id: str) -> None:
        """Update entity state.

        Remove heartbeat check if hub connection state has changed
         and entity is unavailable.
        Update is_connected.
        Schedule new heartbeat check if connected.
        """
        description = self.entity_description
        hub = self.hub

        if event is ItemEvent.CHANGED:
            # Prioritize normal data updates over events
            self._ignore_events = True
            self._connected_by_event = False

        elif event is ItemEvent.ADDED and self._connected_by_event:
            # Hub reachability changes are not client sightings or disconnects.
            return

        elif event is ItemEvent.ADDED and not self.available:
            # From unifi.entity.async_signal_reachable_callback
            # Controller connection state has changed and entity is unavailable
            self._is_connected = False
            hub.remove_heartbeat(self.unique_id)
            return

        if description.is_connected_fn(hub, self._obj_id):
            self._update_heartbeat()

    @callback
    @override
    def async_event_callback(self, event: Event) -> None:
        """Event subscription callback."""
        obj_id = self._obj_id
        if event.mac != obj_id or self._ignore_events:
            return

        hub = self.hub
        now = dt_util.utcnow()
        self._connected_by_event = event.key in self._event_is_on
        if self._connected_by_event:
            hub.remove_heartbeat(self.unique_id)
            self._latest_sighting = now
            self._is_connected = True
            self.async_write_ha_state()
        elif self._is_connected:
            # Stale client records must respect the disconnect grace period.
            self._latest_sighting = now
            hub.update_heartbeat(
                self.unique_id,
                now + self.entity_description.heartbeat_timedelta_fn(hub, obj_id),
            )

    @override
    async def async_added_to_hass(self) -> None:
        """Register callbacks."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{self.hub.signal_heartbeat_missed}_{self.unique_id}",
                self._make_disconnected,
            )
        )

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Disconnect object when removed."""
        await super().async_will_remove_from_hass()
        self.hub.remove_heartbeat(self.unique_id)

    @property
    @override
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Return the client state attributes."""
        if self.entity_description.key != "Client device scanner":
            return None

        client = self.entity_description.object_fn(self.api, self._obj_id)
        raw = client.raw

        attributes_to_check = CLIENT_STATIC_ATTRIBUTES
        if self.is_connected:
            attributes_to_check = CLIENT_CONNECTED_ALL_ATTRIBUTES

        return {k: raw[k] for k in attributes_to_check if k in raw}
