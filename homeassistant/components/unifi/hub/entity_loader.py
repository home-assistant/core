"""UniFi Network entity loader.

Central point to load entities for the different platforms.
Make sure expected clients are available for platforms.
"""

import asyncio
from collections.abc import Callable, Coroutine, Iterator, Mapping, Sequence
from datetime import datetime, timedelta
from functools import partial
import json
from typing import TYPE_CHECKING, Any

import aiounifi
from aiounifi.interfaces.api_handlers import APIHandler, ItemEvent
from aiounifi.models.client import Client
from aiounifi.models.wlan import Wlan

from homeassistant.const import Platform
from homeassistant.core import Event, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from ..const import CLIENT_RESTORE_MAX_AGE, DOMAIN, LOGGER, UNIFI_WIRELESS_CLIENTS
from ..coordinator import (
    FIREWALL_POLICY_POLL_INTERVAL,
    UPDATE_TIMEOUT,
    UnifiDataUpdateCoordinator,
    UnifiDeviceDataUpdateCoordinator,
)
from ..entity import (
    UnifiEntity,
    UnifiEntityDescription,
    async_firewall_policy_id_of_device,
)
from .connection import ACCOUNT_ERRORS, LOGIN_ERRORS, NOT_READY_ERRORS, REQUEST_TIMEOUT

if TYPE_CHECKING:
    from .hub import UnifiHub

CHECK_HEARTBEAT_INTERVAL = timedelta(seconds=1)


@callback
def legacy_wlan_id(wlan: Wlan) -> str | None:
    """Return the ID a WLAN had before UniFi Network 11."""
    raw: Mapping[str, Any] = wlan.raw
    return raw.get("legacy_id")


class UnifiEntityLoader:
    """UniFi Network integration handling platforms for entity registration."""

    def __init__(self, hub: UnifiHub) -> None:
        """Initialize the UniFi entity loader."""
        self.hub = hub
        self._startup_only_api_updaters = (self._async_update_clients_all,)
        self.wireless_clients = hub.hass.data[UNIFI_WIRELESS_CLIENTS]

        self._data_coordinators: dict[int, UnifiDataUpdateCoordinator[Any]] = {
            id(hub.api.clients): UnifiDataUpdateCoordinator(hub, hub.api.clients),
            id(hub.api.devices): UnifiDeviceDataUpdateCoordinator(hub),
            id(hub.api.dpi_apps): UnifiDataUpdateCoordinator(hub, hub.api.dpi_apps),
            id(hub.api.dpi_groups): UnifiDataUpdateCoordinator(hub, hub.api.dpi_groups),
            id(hub.api.firewall_policies): UnifiDataUpdateCoordinator(
                hub,
                hub.api.firewall_policies,
                disable_polling_on_endpoint_not_found=True,
                poll_interval=FIREWALL_POLICY_POLL_INTERVAL,
            ),
            id(hub.api.object_oriented_network_configs): UnifiDataUpdateCoordinator(
                hub,
                hub.api.object_oriented_network_configs,
                disable_polling_on_endpoint_not_found=True,
            ),
            id(hub.api.port_forwarding): UnifiDataUpdateCoordinator(
                hub, hub.api.port_forwarding
            ),
            id(hub.api.traffic_rules): UnifiDataUpdateCoordinator(
                hub,
                hub.api.traffic_rules,
                disable_polling_on_endpoint_not_found=True,
            ),
            id(hub.api.traffic_routes): UnifiDataUpdateCoordinator(
                hub,
                hub.api.traffic_routes,
                disable_polling_on_endpoint_not_found=True,
            ),
            id(hub.api.wlans): UnifiDataUpdateCoordinator(hub, hub.api.wlans),
        }
        self._data_coordinator_aliases: dict[int, int] = {
            id(hub.api.outlets): id(hub.api.devices),
            id(hub.api.ports): id(hub.api.devices),
        }
        for coordinator in self._data_coordinators.values():
            self.hub.config.entry.async_on_unload(coordinator.async_start_discovery())

        self.platforms: list[
            tuple[
                AddEntitiesCallback,
                type[UnifiEntity],
                tuple[UnifiEntityDescription, ...],
                bool,
            ]
        ] = []

        self.known_objects: set[tuple[str, str]] = set()
        """Tuples of entity description key and object ID that have an entity.

        An object stays known while its entity is loaded, or while the
        entity is not added because it is disabled, see known_but_disabled.
        """
        self.known_but_disabled: dict[str, tuple[str, str]] = {}
        """Known objects whose entity is not added because it is disabled.

        Keyed by entity ID, as a disabled entity only reports its removal
        through the entity registry.
        """
        self._renumbered_wlans: set[str] = set()
        """New IDs of WLANs whose entities are moved by a scheduled reload."""
        hub.config.entry.async_on_unload(
            hub.hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED,
                self._async_disabled_entity_updated,
                event_filter=self._async_disabled_entity_filter,
            )
        )

    async def async_load_sites(self) -> None:
        """Load the sites of the console."""
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                await self.hub.api.sites.update()
        except ACCOUNT_ERRORS as err:
            raise ConfigEntryAuthFailed from err
        except (
            TimeoutError,
            json.JSONDecodeError,
            aiounifi.AiounifiException,
        ) as err:
            raise ConfigEntryNotReady(
                "UniFi site information is not available"
            ) from err
        if not self.hub.api.sites.values():
            raise ConfigEntryNotReady("UniFi Network has not listed any site yet")

    async def initialize(self) -> None:
        """Initialize API data and extra client support."""
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                await self.hub.api.system_information.update()
        except ACCOUNT_ERRORS as err:
            raise ConfigEntryAuthFailed from err
        except (*NOT_READY_ERRORS, *LOGIN_ERRORS) as err:
            # A booting console can reject a login for a moment, and the site
            # list right before was readable
            raise ConfigEntryNotReady("UniFi Network application is not ready") from err
        except aiounifi.AiounifiException as err:
            # The application answers, other data can still be loaded
            LOGGER.debug("UniFi Network answered system information with: %r", err)

        await asyncio.gather(
            self._refresh_data(self._startup_only_api_updaters),
            self._refresh_data(
                [
                    coordinator.async_refresh
                    for coordinator in self._data_coordinators.values()
                ]
            ),
        )
        self._move_renumbered_wlans()
        # Subscribed before the platforms, so that they skip a renumbered WLAN
        self.hub.config.entry.async_on_unload(
            self.hub.api.wlans.subscribe(self._async_wlan_added, ItemEvent.ADDED)
        )
        # Pruning removes the entities of clients that weren't restored, so
        # restore must run first
        self._restore_inactive_clients()
        self._prune_entities_of_unlisted_clients()
        self._prune_entities_of_unlisted_devices()
        self._prune_devices_of_unlisted_firewall_policies()
        self.wireless_clients.update_clients(set(self.hub.api.clients.values()))

    async def _async_update_clients_all(self) -> None:
        """Load all known clients to restore inactive ones."""
        async with asyncio.timeout(UPDATE_TIMEOUT):
            await self.hub.api.clients_all.update()

    async def async_resync(self) -> None:
        """Refetch all handler data after a connection is restored."""
        await asyncio.gather(
            *(
                coordinator.async_resync()
                for coordinator in self._data_coordinators.values()
            )
        )

    async def _refresh_data(
        self, updaters: Sequence[Callable[[], Coroutine[Any, Any, None]]]
    ) -> None:
        results = await asyncio.gather(
            *[update() for update in updaters],
            return_exceptions=True,
        )
        for result in results:
            if result is not None:
                LOGGER.warning("Exception on update %s", result)

    @callback
    def _async_new_unique_ids(self, wlan: Wlan, legacy_id: str) -> dict[str, str]:
        """Return new unique IDs by entity ID for entities with a WLAN's legacy ID."""
        return {
            entity.entity_id: entity.unique_id.replace(legacy_id, wlan.id)
            for entity in er.async_entries_for_config_entry(
                er.async_get(self.hub.hass), self.hub.config.entry.entry_id
            )
            if entity.unique_id.endswith(f"-{legacy_id}")
        }

    @callback
    def _async_is_recreated(self, new_unique_ids: dict[str, str]) -> bool:
        """Return if a WLAN already has entities by its new ID, they can be in use."""
        entity_registry = er.async_get(self.hub.hass)
        return any(
            entity_registry.async_get_entity_id(
                entity_id.partition(".")[0], DOMAIN, unique_id
            )
            for entity_id, unique_id in new_unique_ids.items()
        )

    @callback
    def _move_renumbered_wlans(self) -> None:
        """Move WLANs to the ID UniFi Network 11 gave them.

        The registries are saved separately, so a crash can leave a move that is
        only done for the entities or for the device.
        """
        device_registry = dr.async_get(self.hub.hass)
        entity_registry = er.async_get(self.hub.hass)
        entry_id = self.hub.config.entry.entry_id
        for wlan in self.hub.api.wlans.values():
            if (legacy_id := legacy_wlan_id(wlan)) is None:
                continue
            new_unique_ids = self._async_new_unique_ids(wlan, legacy_id)
            if self._async_is_recreated(new_unique_ids):
                continue
            for entity_id, unique_id in new_unique_ids.items():
                entity_registry.async_update_entity(entity_id, new_unique_id=unique_id)
            device = device_registry.async_get_device_by_identifier(
                (DOMAIN, legacy_id), entry_id
            )
            if device and not device_registry.async_get_device_by_identifier(
                (DOMAIN, wlan.id), entry_id
            ):
                LOGGER.info("UniFi WLAN %s changed ID to %s", legacy_id, wlan.id)
                device_registry.async_update_device(
                    device.id, new_identifiers={(DOMAIN, wlan.id)}
                )

    @callback
    def _async_wlan_added(self, event: ItemEvent, obj_id: str) -> None:
        """Reload when WLANs are renumbered, as loaded entities use the old ID."""
        wlan = self.hub.api.wlans[obj_id]
        if (legacy_id := legacy_wlan_id(wlan)) is None:
            return
        new_unique_ids = self._async_new_unique_ids(wlan, legacy_id)
        if not new_unique_ids or self._async_is_recreated(new_unique_ids):
            return
        reload_scheduled = bool(self._renumbered_wlans)
        self._renumbered_wlans.add(obj_id)
        if not reload_scheduled:
            self.hub.hass.config_entries.async_schedule_reload(
                self.hub.config.entry.entry_id
            )

    @callback
    def _restore_inactive_clients(self) -> None:
        """Restore recently seen inactive clients.

        The UniFi controller keeps a record of every client it has ever seen.
        Only clients seen within the retention window, or explicitly selected
        or blocked, are restored.
        """
        api = self.hub.api
        now = dt_util.utcnow()
        always_restore = self._configured_clients()

        for _, mac in self._client_trackers():
            if mac in api.clients or mac in always_restore:
                continue

            client = api.clients_all.get(mac)
            if client is not None and not self._client_is_stale(client, now):
                api.clients.process_raw([dict(client.raw)])

        for mac in always_restore:
            if mac not in api.clients and mac in api.clients_all:
                api.clients.process_raw([dict(api.clients_all[mac].raw)])

    @callback
    def _prune_entities_of_unlisted_clients(self) -> None:
        """Remove the entities and device registry entry of unlisted clients.

        A client is unlisted when the controller no longer reports it, or has
        not seen it within the retention window, so it was not restored.
        Clients selected or blocked in the options are never pruned. Their
        device registry entry is removed with them so the registry does not
        grow.
        """
        api = self.hub.api
        # A failed fetch leaves clients_all empty, which would make every
        # client look unlisted and wipe all of them
        if not api.clients_all.values():
            return

        entity_registry = er.async_get(self.hub.hass)
        device_registry = dr.async_get(self.hub.hass)
        configured = self._configured_clients()

        pruned = 0
        for entity_id, mac in self._client_trackers():
            if mac in api.clients or mac in configured:
                continue

            entity_registry.async_remove(entity_id)
            if device := device_registry.async_get_device_by_connection(
                (dr.CONNECTION_NETWORK_MAC, mac), self.hub.config.entry.entry_id
            ):
                device_registry.async_remove_device(device.id)
            pruned += 1

        if pruned:
            LOGGER.debug("Pruned the entities of %s unlisted UniFi client(s)", pruned)

    @callback
    def _configured_clients(self) -> set[str]:
        """Return the MACs of clients selected or blocked in the options."""
        config = self.hub.config
        return {*config.option_supported_clients, *config.option_block_clients}

    @callback
    def _client_trackers(self) -> Iterator[tuple[str, str]]:
        """Yield the entity ID and MAC of each client tracker in the registry."""
        for entry in er.async_entries_for_config_entry(
            er.async_get(self.hub.hass), self.hub.config.entry.entry_id
        ):
            if entry.domain == Platform.DEVICE_TRACKER and "-" in entry.unique_id:
                yield entry.entity_id, entry.unique_id.split("-", 1)[1]

    @callback
    def _client_is_stale(self, client: Client, now: datetime) -> bool:
        """Return if a client has not been seen within the retention window."""
        last_seen = dt_util.utc_from_timestamp(client.last_seen or 0)
        return now - last_seen > CLIENT_RESTORE_MAX_AGE

    @callback
    def _prune_entities_of_unlisted_devices(self) -> None:
        """Remove device registry entries of unlisted network devices.

        An entry is kept while its MAC is a listed network device. A network
        device can also appear in clients_all, for example when it was added
        as a client to reserve its IP, so the client lists and the clients
        selected or blocked in the options are checked too. Client entries
        share the registry, keyed by MAC, so the same check keeps those of
        listed clients and removes those of unlisted ones. Removing an entry
        removes the entities attached to it.
        """
        api = self.hub.api
        # A failed fetch leaves its list empty, so both lists have to be loaded
        # before an entry missing from them is taken as removed
        if not api.clients_all.values() or not api.devices.values():
            return

        device_registry = dr.async_get(self.hub.hass)
        configured = self._configured_clients()
        pruned = 0
        for device in dr.async_entries_for_config_entry(
            device_registry, self.hub.config.entry.entry_id
        ):
            macs = {
                value
                for connection_type, value in device.connections
                if connection_type == dr.CONNECTION_NETWORK_MAC
            }
            if not macs or any(
                mac in api.clients
                or mac in api.clients_all
                or mac in configured
                or mac in api.devices
                for mac in macs
            ):
                continue
            device_registry.async_remove_device(device.id)
            pruned += 1

        if pruned:
            LOGGER.debug(
                "Pruned %s UniFi device registry entries no longer listed", pruned
            )

    @callback
    def _prune_devices_of_unlisted_firewall_policies(self) -> None:
        """Remove the child devices of firewall policies no longer listed.

        Firewall policies are only polled, so a deleted policy is noticed when
        the list is loaded at startup. Removing a child device removes the
        entities attached to it, disabled ones included.
        """
        policies = self.hub.api.firewall_policies
        coordinator = self._data_coordinators[id(policies)]
        # A failed fetch leaves the list empty, while a loaded list always has
        # the predefined policies
        if not coordinator.last_update_success or not policies.values():
            return

        device_registry = dr.async_get(self.hub.hass)
        pruned = 0
        for device in dr.async_child_entries_for_config_entry(
            device_registry, self.hub.config.entry.entry_id
        ):
            policy_id = async_firewall_policy_id_of_device(device)
            if policy_id is None or policy_id in policies:
                continue
            device_registry.async_remove_device(device.id)
            pruned += 1

        if pruned:
            LOGGER.debug(
                "Pruned the devices of %s UniFi firewall policies no longer listed",
                pruned,
            )

    @callback
    def register_platform(
        self,
        async_add_entities: AddEntitiesCallback,
        entity_class: type[UnifiEntity],
        descriptions: tuple[UnifiEntityDescription, ...],
        requires_admin: bool = False,
    ) -> None:
        """Register UniFi entity platforms."""
        self.platforms.append(
            (async_add_entities, entity_class, descriptions, requires_admin)
        )

    @callback
    def load_entities(self) -> None:
        """Load entities into the registered UniFi platforms."""
        for (
            async_add_entities,
            entity_class,
            descriptions,
            requires_admin,
        ) in self.platforms:
            if requires_admin and not self.hub.is_admin:
                continue
            self._load_entities(entity_class, descriptions, async_add_entities)

    @callback
    def _should_add_entity(
        self, description: UnifiEntityDescription, obj_id: str
    ) -> bool:
        """Validate if entity is allowed and supported before creating it."""
        return bool(
            not self.is_known(description, obj_id)
            and description.allowed_fn(self.hub, obj_id)
            and description.supported_fn(self.hub, obj_id)
        )

    @callback
    def is_known(self, description: UnifiEntityDescription, obj_id: str) -> bool:
        """Return if the object has an entity, loaded or disabled."""
        return (
            obj_id in self._renumbered_wlans
            or (description.key, obj_id) in self.known_objects
        )

    @callback
    def _async_disabled_entity_filter(
        self, event_data: er.EventEntityRegistryUpdatedData
    ) -> bool:
        """Pass the removal or renaming of a disabled entity."""
        if event_data["action"] == "remove":
            return event_data["entity_id"] in self.known_but_disabled
        return (
            event_data["action"] == "update"
            and "old_entity_id" in event_data
            and event_data["old_entity_id"] in self.known_but_disabled
        )

    @callback
    def _async_disabled_entity_updated(
        self, event: Event[er.EventEntityRegistryUpdatedData]
    ) -> None:
        """Forget the object of a removed disabled entity, or follow its new ID."""
        data = event.data
        if data["action"] == "remove":
            self.known_objects.discard(self.known_but_disabled.pop(data["entity_id"]))
            return
        if TYPE_CHECKING:
            assert data["action"] == "update"
        self.known_but_disabled[data["entity_id"]] = self.known_but_disabled.pop(
            data["old_entity_id"]
        )

    @callback
    def get_data_update_coordinator[HandlerT: APIHandler](
        self, handler: HandlerT
    ) -> UnifiDataUpdateCoordinator[HandlerT]:
        """Return the data coordinator for a handler."""
        handler_id = id(handler)
        resolved_handler_id = self._data_coordinator_aliases.get(handler_id, handler_id)
        return self._data_coordinators[resolved_handler_id]

    @callback
    def _load_entities(
        self,
        unifi_platform_entity: type[UnifiEntity],
        descriptions: tuple[UnifiEntityDescription, ...],
        async_add_entities: AddEntitiesCallback,
    ) -> None:
        """Load entities and subscribe for future entities."""

        @callback
        def add_unifi_entities() -> None:
            """Add currently known UniFi entities."""
            async_add_entities(
                unifi_platform_entity(obj_id, self.hub, description)
                for description in descriptions
                for obj_id in description.api_handler_fn(self.hub.api)
                if self._should_add_entity(description, obj_id)
            )

        add_unifi_entities()
        self.hub.adoption.async_on_adoption(add_unifi_entities)

        self.hub.config.entry.async_on_unload(
            async_dispatcher_connect(
                self.hub.hass,
                self.hub.signal_options_update,
                add_unifi_entities,
            )
        )

        # Subscribe for future entities

        @callback
        def create_unifi_entity(
            description: UnifiEntityDescription, event: ItemEvent, obj_id: str
        ) -> None:
            """Create new UniFi entity on event."""
            if self._should_add_entity(description, obj_id):
                async_add_entities(
                    [unifi_platform_entity(obj_id, self.hub, description)]
                )

        for description in descriptions:
            description.api_handler_fn(self.hub.api).subscribe(
                partial(create_unifi_entity, description), ItemEvent.ADDED
            )
