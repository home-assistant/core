"""Data Update Coordinator for Proxmox VE integration."""

import asyncio
from collections import Counter
from collections.abc import Callable, Coroutine, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
import logging
from typing import Any, override

from aioproxmox import ProxmoxVE
from aioproxmox.exceptions import (
    ProxmoxAPIError,
    ProxmoxAuthError,
    ProxmoxConnectionError,
    ProxmoxError,
    ProxmoxSSLError,
    ProxmoxTimeoutError,
)
from aioproxmox.model import PVEPermissions
from aioproxmox.model.pve import (
    ClusterContainerResource,
    ClusterNodeResource,
    ClusterQemuResource,
    ClusterResourcesCollection,
    ContainerResource,
    NodeAptUpdateProperty,
    NodeRRDRow,
    NodeStorageResource,
    NodeTask,
    NodeVersion,
    OperationalStatus,
    QemuAgentStatus,
    QemuResource,
)
from aioproxmox.privileges import required_privileges
from yarl import URL

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_PORT,
    CONF_TOKEN,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
    UpdateFailedUnreachable,
)

from .common import sanitize_config_entry
from .const import (
    CONF_TOKEN_ID,
    CONF_TOKEN_SECRET,
    DEFAULT_TIMEOUT,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
)
from .helpers import has_privileges

type ProxmoxConfigEntry = ConfigEntry[ProxmoxRuntimeData]

STATUS_UPDATE_INTERVAL = timedelta(seconds=60)
SOFTWARE_UPDATE_INTERVAL = timedelta(minutes=30)
AGENT_UPDATE_INTERVAL = timedelta(seconds=60)
GUEST_MAC_UPDATE_INTERVAL = timedelta(hours=1)
# Read a few guest configs at a time, leaving pveproxy workers for other calls
GUEST_CONFIG_READS = 4
# How far before the newest RRD row a network rate may come from: the newest
# row is the minute in progress and can miss values, the one before is whole
NETWORK_RATE_MAX_AGE = timedelta(minutes=2)

# Proxmox VE runs an API call in one of the (by default 3) pveproxy workers of
# the node of the VM, and a silent agent holds the worker for 3 seconds, so
# leave a worker free for the other calls
AGENT_PINGS_PER_NODE = 2
# What Proxmox VE requires to ping a guest agent, from its API schema
AGENT_PING_CHECK = required_privileges("POST", "nodes/{node}/qemu/{vmid}/agent/ping")
APT_UPDATE_CHECK = required_privileges("GET", "nodes/{node}/apt/update")

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class NetworkRateContext:
    """Entity context of a node network rate sensor."""

    node: str


@dataclass(slots=True, kw_only=True)
class NodeResources:
    """Raw API resources fetched for a single Proxmox node."""

    vms: list[QemuResource]
    containers: list[ContainerResource]
    storages: list[NodeStorageResource]
    backups: list[NodeTask]
    network_in: float | None = None
    network_out: float | None = None
    # Whether the network rate was read, and the error if that failed
    network_rate_read: bool = False
    network_rate_error: ProxmoxError | None = None


@dataclass(slots=True, kw_only=True)
class ProxmoxNodeData:
    """All resources for a single Proxmox node."""

    node: ClusterNodeResource
    vms: dict[int, QemuResource] = field(default_factory=dict)
    containers: dict[int, ContainerResource] = field(default_factory=dict)
    storages: dict[str, NodeStorageResource] = field(default_factory=dict)
    backups: list[NodeTask] = field(default_factory=list)
    # Bytes per second over the node's physical interfaces
    network_in: float | None = None
    network_out: float | None = None


@dataclass(slots=True, kw_only=True)
class ProxmoxNodeSoftware:
    """Version and pending updates of a single Proxmox node."""

    version: NodeVersion
    update: list[NodeAptUpdateProperty] | None


@dataclass(slots=True, kw_only=True)
class ProxmoxRuntimeData:
    """Runtime data of a Proxmox VE config entry."""

    status: ProxmoxStatusCoordinator
    software: ProxmoxSoftwareCoordinator
    agent: ProxmoxAgentCoordinator
    guest_macs: ProxmoxGuestMacCoordinator


async def _gather_per_key[_K, _T](
    coros: dict[_K, Coroutine[Any, Any, _T]],
) -> tuple[dict[_K, _T], dict[_K, ProxmoxAPIError]]:
    """Run a fetch per node or guest in parallel, collecting the API errors.

    Other errors concern the connection to the API host, so they fail the refresh,
    as does every fetch failing.
    """
    results = await asyncio.gather(*coros.values(), return_exceptions=True)
    data: dict[_K, _T] = {}
    failed: dict[_K, ProxmoxAPIError] = {}
    for key, result in zip(coros, results, strict=True):
        if isinstance(result, ProxmoxAPIError):
            failed[key] = result
        elif isinstance(result, BaseException):
            raise result
        else:
            data[key] = result
    if failed and not data:
        raise next(iter(failed.values()))
    return data, failed


def _log_failed_nodes(
    what: str,
    previous: set[str],
    failed: Mapping[str, ProxmoxError],
    succeeded: set[str],
) -> None:
    """Log nodes that started failing or recovered."""
    for node in failed.keys() - previous:
        _LOGGER.info("Failed to fetch the %s of node %s: %s", what, node, failed[node])
    for node in previous & succeeded:
        _LOGGER.info("Fetching the %s of node %s works again", what, node)


@contextmanager
def _translate_update_errors() -> Generator[None]:
    """Translate aioproxmox errors raised during a coordinator update."""
    try:
        yield
    except ProxmoxAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN,
            translation_key="invalid_auth",
        ) from err
    except ProxmoxSSLError as err:
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="ssl_error",
        ) from err
    except ProxmoxTimeoutError as err:
        raise UpdateFailedUnreachable(
            translation_domain=DOMAIN,
            translation_key="timeout_connect",
        ) from err
    except ProxmoxAPIError as err:
        raise UpdateFailed(
            translation_domain=DOMAIN,
            translation_key="api_error_details",
        ) from err
    except ProxmoxConnectionError as err:
        raise UpdateFailedUnreachable(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
        ) from err


class ProxmoxStatusCoordinator(DataUpdateCoordinator[dict[str, ProxmoxNodeData]]):
    """Coordinator for the status of Proxmox VE nodes, guests and storages."""

    config_entry: ProxmoxConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ProxmoxConfigEntry,
    ) -> None:
        """Initialize the Proxmox VE status coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_status",
            update_interval=STATUS_UPDATE_INTERVAL,
        )
        self.proxmox: ProxmoxVE

        self.known_nodes: set[str] = set()
        self.known_vms: set[int] = set()
        self.known_containers: set[int] = set()
        # The node each guest runs on, by vmid, which PVE keeps unique across
        # VMs and containers
        self.guest_nodes: dict[int, str] = {}
        # The vmids in guest_nodes that are containers; the others are VMs
        self.container_ids: set[int] = set()
        # Whether a storage was shared when its entities were created
        self.known_storages: dict[tuple[str, str], bool] = {}
        self.permissions = PVEPermissions()
        # Online nodes whose resources could not be fetched in the last refresh
        self.failed_nodes: set[str] = set()
        # Online nodes whose network rate could not be read in the last refresh
        self.failed_network_rate_nodes: set[str] = set()

        self.new_nodes_callbacks: list[Callable[[list[ProxmoxNodeData]], None]] = []
        self.new_vms_callbacks: list[
            Callable[[list[tuple[ProxmoxNodeData, QemuResource]]], None]
        ] = []
        self.new_containers_callbacks: list[
            Callable[[list[tuple[ProxmoxNodeData, ContainerResource]]], None]
        ] = []
        self.new_storages_callbacks: list[
            Callable[[list[tuple[ProxmoxNodeData, NodeStorageResource]]], None]
        ] = []

    @override
    async def _async_setup(self) -> None:
        """Set up the coordinator."""
        try:
            await self._init_proxmox()
        except ProxmoxAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except ProxmoxSSLError as err:
            raise ConfigEntryError(
                translation_domain=DOMAIN,
                translation_key="ssl_error",
            ) from err
        except ProxmoxTimeoutError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="timeout_connect",
            ) from err
        except ProxmoxAPIError as err:
            if 400 <= err.status < 500:
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="permissions_error"
                ) from err
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="api_error_details",
            ) from err
        except ProxmoxConnectionError as err:
            raise UpdateFailedUnreachable(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from err

    @override
    async def _async_update_data(self) -> dict[str, ProxmoxNodeData]:
        """Fetch data from Proxmox VE API."""
        with _translate_update_errors():
            cluster_resources, node_resources, failed = await self._fetch_all_nodes()

        fetched = {
            node.node
            for node in cluster_resources.nodes
            if node.status == OperationalStatus.ONLINE
        } - failed.keys()
        _log_failed_nodes("resources", self.failed_nodes, failed, fetched)
        self.failed_nodes = set(failed)
        network_rate_failed = {
            name: resources.network_rate_error
            for name, resources in node_resources.items()
            if resources.network_rate_error is not None
        }
        network_rate_fetched = {
            name
            for name, resources in node_resources.items()
            if resources.network_rate_read and resources.network_rate_error is None
        }
        _log_failed_nodes(
            "network rate",
            self.failed_network_rate_nodes,
            network_rate_failed,
            network_rate_fetched,
        )
        # A node that was not read this time, say because it went offline, stays
        # marked until a read works again or it leaves the cluster
        self.failed_network_rate_nodes = (
            (self.failed_network_rate_nodes - network_rate_fetched)
            & {node.node for node in cluster_resources.nodes}
        ) | network_rate_failed.keys()
        previous_data = self.data or {}
        data: dict[str, ProxmoxNodeData] = {}
        for node in cluster_resources.nodes:
            if (resources := node_resources.get(node.node)) is None:
                # Keep the last known guests, so they are not added again on recovery
                previous = previous_data.get(node.node)
                data[node.node] = (
                    replace(previous, node=node)
                    if previous is not None
                    else ProxmoxNodeData(node=node)
                )
                continue
            data[node.node] = ProxmoxNodeData(
                node=node,
                vms={vm.vmid: vm for vm in resources.vms},
                containers={
                    container.vmid: container for container in resources.containers
                },
                storages={s.storage: s for s in resources.storages},
                backups=resources.backups,
                network_in=resources.network_in,
                network_out=resources.network_out,
            )

        previous_guest_nodes = self.guest_nodes
        cluster_guests: list[ClusterQemuResource | ClusterContainerResource] = [
            *cluster_resources.qemu,
            *cluster_resources.lxc,
        ]
        # A node that answered knows its own guests best; cluster resources
        # cover the guests of offline and failed nodes.
        self.guest_nodes = {
            guest.vmid: guest.node for guest in cluster_guests if guest.node in data
        }
        self.container_ids = {
            guest.vmid
            for guest in cluster_resources.lxc
            if guest.vmid in self.guest_nodes
        }
        for node_name, node_data in data.items():
            if node_name not in self.failed_nodes:
                self.guest_nodes.update(
                    dict.fromkeys((*node_data.vms, *node_data.containers), node_name)
                )
                self.container_ids.difference_update(node_data.vms)
                self.container_ids.update(node_data.containers)

        self._async_add_remove_nodes(data)
        self._async_update_moved_guests(data, previous_guest_nodes)

        # aioproxmox reads the permissions again as part of a request, once
        # they are older than its max age. The entities are created from the
        # permissions, so set them up again with the new ones.
        if self.proxmox.permissions != self.permissions:
            _LOGGER.info(
                "The permissions of the Proxmox VE user changed, reloading %s",
                self.config_entry.title,
            )
            # A refresh before the reload starts must not schedule another
            self.permissions = self.proxmox.permissions
            self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        return data

    async def _init_proxmox(self) -> None:
        """Initialize ProxmoxVE instance."""
        data = sanitize_config_entry(self.config_entry.data)
        auth_kwargs: dict[str, Any] = {
            "password": data.get(CONF_PASSWORD),
        }
        if data.get(CONF_TOKEN):
            auth_kwargs = {
                "token_name": data[CONF_TOKEN_ID],
                "token_value": data[CONF_TOKEN_SECRET],
            }
        _LOGGER.debug(
            "Connecting as %s to %s using %s",
            data[CONF_USERNAME],
            data[CONF_HOST],
            auth_kwargs.keys(),
        )
        verify_ssl = data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL)
        self.proxmox = ProxmoxVE(
            async_get_clientsession(self.hass, verify_ssl=verify_ssl),
            host=data[CONF_HOST],
            port=data[CONF_PORT],
            user=data[CONF_USERNAME],
            verify_ssl=verify_ssl,
            timeout=DEFAULT_TIMEOUT,
            **auth_kwargs,
        )

        await self.proxmox.connect()
        self.permissions = await self.proxmox.access.permissions()

    async def _fetch_all_nodes(
        self,
    ) -> tuple[
        ClusterResourcesCollection,
        dict[str, NodeResources],
        dict[str, ProxmoxAPIError],
    ]:
        """Fetch all nodes with their VMs, containers, storages, etc."""
        cluster_resources = await self.proxmox.cluster.resources()
        # The node VM list reports host memory; cluster resources carry the
        # guest memory that pvestatd reads from the balloon driver.
        guest_memory = {vm.vmid: vm.mem for vm in cluster_resources.qemu}
        # Only nodes with an enabled rate sensor, from the next refresh after setup
        network_rate_nodes = {
            context.node
            for context in self.async_contexts()
            if isinstance(context, NetworkRateContext)
        }
        # Offline nodes are not fetched, so they don't count towards every node failing
        node_resources, failed = await _gather_per_key(
            {
                node.node: self._get_node_data(
                    node, guest_memory, node.node in network_rate_nodes
                )
                for node in cluster_resources.nodes
                if node.status == OperationalStatus.ONLINE
            }
        )
        for node in cluster_resources.nodes:
            if node.status != OperationalStatus.ONLINE:
                _LOGGER.debug(
                    "Node %s is offline, skipping VM/container/storage fetch",
                    node.node,
                )
                node_resources[node.node] = NodeResources(
                    vms=[],
                    containers=[],
                    storages=[],
                    backups=[],
                )
        return cluster_resources, node_resources, failed

    async def _get_node_data(
        self,
        node: ClusterNodeResource,
        guest_memory: dict[int, int],
        read_network_rate: bool,
    ) -> NodeResources:
        """Get vms, containers, storages, etc. for a node."""

        node_endpoint = self.proxmox.nodes(node.node)
        vms = [
            replace(vm, mem=guest_memory.get(vm.vmid, vm.mem))
            for vm in await node_endpoint.qemu_all()
        ]
        containers = await node_endpoint.lxc_all()
        storage_resources = await node_endpoint.storage()
        storages = storage_resources.storages
        node_tasks = await node_endpoint.tasks(typefilter="vzdump", limit=1)
        backups = node_tasks.tasks
        network_rate: tuple[float | None, float | None] = (None, None)
        network_rate_error: ProxmoxError | None = None
        try:
            if read_network_rate:
                network_rate = await self._get_node_network_rate(node)
        except ProxmoxAuthError, ProxmoxConnectionError:
            raise
        except ProxmoxError as err:
            # Only the network rate sensors depend on this read
            network_rate_error = err

        return NodeResources(
            vms=vms,
            containers=containers,
            storages=storages,
            backups=backups,
            network_in=network_rate[0],
            network_out=network_rate[1],
            network_rate_read=read_network_rate,
            network_rate_error=network_rate_error,
        )

    async def _get_node_network_rate(
        self, node: ClusterNodeResource
    ) -> tuple[float | None, float | None]:
        """Get the recent incoming and outgoing network rate of a node."""
        rows = (await self.proxmox.nodes(node.node).rrddata()).rows
        if not rows:
            return None, None
        oldest = rows[-1].time - NETWORK_RATE_MAX_AGE.total_seconds()
        recent: list[NodeRRDRow] = [row for row in rows if row.time >= oldest]
        return (
            next(
                (row.netin for row in reversed(recent) if row.netin is not None), None
            ),
            next(
                (row.netout for row in reversed(recent) if row.netout is not None), None
            ),
        )

    def _async_add_remove_nodes(self, data: dict[str, ProxmoxNodeData]) -> None:
        """Add new nodes/VMs/containers, track removals."""
        self._async_migrate_local_storage_devices(data)
        current_nodes = set(data.keys())
        self.known_nodes &= current_nodes
        new_nodes = current_nodes - self.known_nodes
        if new_nodes:
            _LOGGER.debug("New nodes found: %s", new_nodes)
            self.known_nodes.update(new_nodes)
            new_node_data = [data[node_name] for node_name in new_nodes]
            device_registry = dr.async_get(self.hass)
            for node_data in new_node_data:
                device_registry.async_get_or_create_from_info(
                    config_entry_id=self.config_entry.entry_id,
                    device_info=node_device_info(self, node_data),
                )
            for nodes_callback in self.new_nodes_callbacks:
                nodes_callback(new_node_data)

        # And yes, track new VM's and containers as well
        current_vms = {
            (node_name, vmid)
            for node_name, node_data in data.items()
            for vmid in node_data.vms
            if self.guest_nodes.get(vmid) == node_name
        }
        # A guest stays known while the cluster lists it, also when its node is down
        self.known_vms &= self.guest_nodes.keys() - self.container_ids
        new_vms = {guest for guest in current_vms if guest[1] not in self.known_vms}
        if new_vms:
            _LOGGER.debug("New VMs found: %s", new_vms)
            self.known_vms.update(vmid for _, vmid in new_vms)
            new_vm_data = [
                (data[node_name], data[node_name].vms[vmid])
                for node_name, vmid in new_vms
            ]
            for vms_callback in self.new_vms_callbacks:
                vms_callback(new_vm_data)

        current_containers = {
            (node_name, vmid)
            for node_name, node_data in data.items()
            for vmid in node_data.containers
            if self.guest_nodes.get(vmid) == node_name
        }
        self.known_containers &= self.container_ids
        new_containers = {
            guest
            for guest in current_containers
            if guest[1] not in self.known_containers
        }
        if new_containers:
            _LOGGER.debug("New containers found: %s", new_containers)
            self.known_containers.update(vmid for _, vmid in new_containers)
            new_container_data = [
                (data[node_name], data[node_name].containers[vmid])
                for node_name, vmid in new_containers
            ]
            for containers_callback in self.new_containers_callbacks:
                containers_callback(new_container_data)

        current_storages = {
            (node_name, storage_name): storage.shared
            for node_name, node_data in data.items()
            for storage_name, storage in node_data.storages.items()
        }
        # An unread node lists no storages, but still has them
        unread_nodes = self._unread_nodes(data)
        self.known_storages = {
            key: shared
            for key, shared in self.known_storages.items()
            if key in current_storages or key[0] in unread_nodes
        }
        new_storages = current_storages.keys() - self.known_storages.keys()
        if new_storages:
            _LOGGER.debug("New storages found: %s", new_storages)
            self.known_storages = current_storages | self.known_storages
            new_storage_data = [
                (data[node_name], data[node_name].storages[storage_name])
                for node_name, storage_name in new_storages
            ]
            for storages_callback in self.new_storages_callbacks:
                storages_callback(new_storage_data)

        self._async_remove_stale_devices(data)

    def _unread_nodes(self, data: dict[str, ProxmoxNodeData]) -> set[str]:
        """Return the nodes that are offline or whose resources failed to fetch."""
        return {
            node_name
            for node_name, node_data in data.items()
            if node_name in self.failed_nodes
            or node_data.node.status != OperationalStatus.ONLINE
        }

    @callback
    def _node_device_id(self, node_data: ProxmoxNodeData) -> str | None:
        """Return the id of the device of a node, if it is registered."""
        entry_id = self.config_entry.entry_id
        device = dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, f"{entry_id}_node_{node_data.node.id}"), entry_id
        )
        return device.id if device else None

    @callback
    def _async_migrate_local_storage_devices(
        self, data: dict[str, ProxmoxNodeData]
    ) -> None:
        """Leave a device that local storages of several nodes shared to one node.

        That is the node it is linked to, once that is read, or any other if that one
        doesn't list the storage. The storage entities then turn it into a child device,
        keeping its id.
        """
        registry = dr.async_get(self.hass)
        entity_registry = er.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        node_prefixes = tuple(f"{entry_id}_{node_name}_" for node_name in data)
        unread_nodes = self._unread_nodes(data)
        # A device that is in use waits for a reload
        in_use = {name for (_, name), shared in self.known_storages.items() if shared}
        for node_name, node_data in data.items():
            for storage_name, storage in node_data.storages.items():
                if (
                    storage.shared
                    or storage_name in in_use
                    or (node_name, storage_name) in self.known_storages
                ):
                    continue
                device = registry.async_get_device_by_identifier(
                    (DOMAIN, f"{entry_id}_storage_{storage_name}"), entry_id
                )
                identifier = (DOMAIN, f"{entry_id}_storage_{node_name}/{storage_name}")
                if (
                    device
                    and device.via_device_id
                    not in {
                        self._node_device_id(other)
                        for name, other in data.items()
                        if name != node_name
                        and (name in unread_nodes or storage_name in other.storages)
                    }
                    and not registry.async_get_child_device_by_identifier(
                        identifier, entry_id
                    )
                ):
                    # Entities of nodes that left the cluster would stay on the device
                    for entity in er.async_entries_for_device(
                        entity_registry, device.id, include_disabled_entities=True
                    ):
                        if (
                            entity.config_entry_id == entry_id
                            and not entity.unique_id.startswith(node_prefixes)
                        ):
                            entity_registry.async_remove(entity.entity_id)
                    registry.async_update_device(
                        device.id, new_identifiers={identifier}
                    )

    @callback
    def _async_remove_stale_devices(self, data: dict[str, ProxmoxNodeData]) -> None:
        """Remove devices for nodes/VMs/containers/storages no longer present."""
        registry = dr.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        # Without previous data (after a reload) an unread node lists nothing
        unread_node_device_ids = {
            self._node_device_id(data[node]) for node in self._unread_nodes(data)
        } - {None}
        valid_identifiers: set[str] = set()
        for node_data in data.values():
            valid_identifiers.add(
                f"{self.config_entry.entry_id}_node_{node_data.node.id}"
            )
        # Entities keep their device until a reload, also when the storage was marked
        # as shared or local in the meantime
        valid_identifiers.update(
            f"{entry_id}_storage_{storage_name if shared else f'{node}/{storage_name}'}"
            for (node, storage_name), shared in self.known_storages.items()
        )

        valid_identifiers.update(
            f"{entry_id}_{'container' if vmid in self.container_ids else 'vm'}_{vmid}"
            for vmid in self.guest_nodes
        )

        # Removing a node removes its child devices, so look at those first
        devices: list[dr.ChildDeviceEntry | dr.DeviceEntry] = [
            *dr.async_child_entries_for_config_entry(registry, entry_id),
            *dr.async_entries_for_config_entry(registry, entry_id),
        ]
        for device in devices:
            node_device_id = (
                device.parent_device_id
                if isinstance(device, dr.ChildDeviceEntry)
                else device.via_device_id
            )
            if unread_node_device_ids & {device.id, node_device_id}:
                continue
            if not any(
                identifier[0] == DOMAIN and identifier[1] in valid_identifiers
                for identifier in device.identifiers
            ):
                _LOGGER.debug("Removing stale device: %s", device.identifiers)
                registry.async_remove_device(device.id)

    @callback
    def _async_update_moved_guests(
        self, data: dict[str, ProxmoxNodeData], previous: dict[int, str]
    ) -> None:
        """Link the devices of migrated guests to their new node."""
        registry = dr.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        for vmid, node_name in self.guest_nodes.items():
            if previous.get(vmid, node_name) == node_name:
                continue
            node_device = registry.async_get_device_by_identifier(
                (DOMAIN, f"{entry_id}_node_{data[node_name].node.id}"), entry_id
            )
            for kind in ("vm", "container"):
                guest_device = registry.async_get_device_by_identifier(
                    (DOMAIN, f"{entry_id}_{kind}_{vmid}"), entry_id
                )
                if guest_device is not None and node_device is not None:
                    registry.async_update_device(
                        guest_device.id, via_device_id=node_device.id
                    )


class ProxmoxSoftwareCoordinator(DataUpdateCoordinator[dict[str, ProxmoxNodeSoftware]]):
    """Coordinator for the version and pending updates of Proxmox VE nodes."""

    config_entry: ProxmoxConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ProxmoxConfigEntry,
        status: ProxmoxStatusCoordinator,
    ) -> None:
        """Initialize the Proxmox VE software coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_software",
            update_interval=SOFTWARE_UPDATE_INTERVAL,
        )
        self.status = status
        # Online nodes whose software could not be fetched in the last refresh
        self.failed_nodes: set[str] = set()
        config_entry.async_on_unload(
            status.async_add_listener(self._async_status_updated)
        )

    @override
    async def _async_update_data(self) -> dict[str, ProxmoxNodeSoftware]:
        """Fetch version and pending updates of the online nodes."""
        with _translate_update_errors():
            data, failed = await _gather_per_key(
                {node: self._get_node_software(node) for node in self._online_nodes()}
            )
        _log_failed_nodes("software", self.failed_nodes, failed, set(data))
        self.failed_nodes = set(failed)
        return data

    def _online_nodes(self) -> set[str]:
        """Return the names of the online nodes."""
        return {
            node_data.node.node
            for node_data in self.status.data.values()
            if node_data.node.status == OperationalStatus.ONLINE
        }

    async def _get_node_software(self, node: str) -> ProxmoxNodeSoftware:
        """Get the version and pending updates of a node."""
        node_endpoint = self.status.proxmox.nodes(node)
        update: list[NodeAptUpdateProperty] | None = None
        if has_privileges(self.status.permissions, APT_UPDATE_CHECK, node=node):
            update = (await node_endpoint.apt().update()).items
        return ProxmoxNodeSoftware(version=await node_endpoint.version(), update=update)

    @callback
    def _async_status_updated(self) -> None:
        """Fetch the software of nodes that came online since the last refresh."""
        if (
            self.data is not None
            and self.last_update_success
            and self._online_nodes() - self.data.keys() - self.failed_nodes
        ):
            self.config_entry.async_create_background_task(
                self.hass, self.async_request_refresh(), "proxmoxve_software"
            )


class ProxmoxAgentCoordinator(DataUpdateCoordinator[dict[int, QemuAgentStatus]]):
    """Coordinator pinging the QEMU guest agent of the VMs."""

    config_entry: ProxmoxConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ProxmoxConfigEntry,
        status: ProxmoxStatusCoordinator,
    ) -> None:
        """Initialize the Proxmox VE guest agent coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_agent",
            update_interval=AGENT_UPDATE_INTERVAL,
        )
        self.status = status
        # VMs with a configured guest agent, which have an entity
        self.known_agents: set[int] = set()
        self.new_agents_callbacks: list[Callable[[list[int]], None]] = []
        self.failed_agents: set[int] = set()
        # Keep pinging without entities listening, to find agents getting configured
        config_entry.async_on_unload(self.async_add_listener(lambda: None))

    @override
    async def _async_update_data(self) -> dict[int, QemuAgentStatus]:
        """Ping the guest agent of the VMs on the nodes that answered.

        Stopped VMs are pinged too: Proxmox answers whether an agent is
        configured before checking the VM runs, so this costs no wait.
        """
        pingable = self._pingable_vms()
        limits = {
            node: asyncio.Semaphore(AGENT_PINGS_PER_NODE)
            for node in set(pingable.values())
        }
        with _translate_update_errors():
            data, failed = await _gather_per_key(
                {
                    vmid: self._ping(node, vmid, limits[node])
                    for vmid, node in pingable.items()
                }
            )
        for vmid in failed.keys() - self.failed_agents:
            _LOGGER.info(
                "Failed to ping the guest agent of VM %s: %s", vmid, failed[vmid]
            )
        for vmid in self.failed_agents & data.keys():
            _LOGGER.info("Pinging the guest agent of VM %s works again", vmid)
        self.failed_agents = set(failed)
        self._async_add_remove_agents(data)
        return data

    async def _ping(
        self, node: str, vmid: int, limit: asyncio.Semaphore
    ) -> QemuAgentStatus:
        """Ping the guest agent of a VM, with a limited number per node at once."""
        async with limit:
            return await self.status.proxmox.nodes(node).qemu(vmid).agent.ping()

    def _pingable_vms(self) -> dict[int, str]:
        """Return the node of each VM whose guest agent may be pinged."""
        status = self.status
        return {
            vmid: node
            for node, node_data in status.data.items()
            if node_data.node.status == OperationalStatus.ONLINE
            and node not in status.failed_nodes
            for vmid in node_data.vms
            if status.guest_nodes.get(vmid) == node
            and has_privileges(status.permissions, AGENT_PING_CHECK, vmid=vmid)
        }

    @callback
    def _async_add_remove_agents(self, data: dict[int, QemuAgentStatus]) -> None:
        """Add entities for agents that got configured, remove deconfigured ones."""
        # Deleted VMs lose their entities with their device
        self.known_agents &= self.status.guest_nodes.keys()

        # Also after a restart, when the agent was deconfigured in between
        registry = er.async_get(self.hass)
        for vmid, agent_status in data.items():
            if agent_status != QemuAgentStatus.NOT_CONFIGURED:
                continue
            self.known_agents.discard(vmid)
            if entity_id := registry.async_get_entity_id(
                Platform.BINARY_SENSOR,
                DOMAIN,
                f"{self.config_entry.entry_id}_{vmid}_guest_agent",
            ):
                _LOGGER.debug("Guest agent of VM %s no longer configured", vmid)
                registry.async_remove(entity_id)

        # Any other answer means an agent is configured, as Proxmox checks
        # that before it checks the VM runs
        new_agents = [
            vmid
            for vmid, agent_status in data.items()
            if agent_status != QemuAgentStatus.NOT_CONFIGURED
            and vmid not in self.known_agents
        ]
        if new_agents:
            _LOGGER.debug("New guest agents found: %s", new_agents)
            self.known_agents.update(new_agents)
            for agents_callback in self.new_agents_callbacks:
                agents_callback(new_agents)


class ProxmoxGuestMacCoordinator(
    DataUpdateCoordinator[dict[tuple[str, int], list[str]]]
):
    """Coordinator reading the MAC addresses of the guests from their configs.

    The data is keyed by kind ("vm" or "container") and vmid, as the device
    identifiers are. After each read, the MACs are set as device connections.
    """

    config_entry: ProxmoxConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ProxmoxConfigEntry,
        status: ProxmoxStatusCoordinator,
    ) -> None:
        """Initialize the Proxmox VE guest MAC coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=f"{DOMAIN}_guest_macs",
            update_interval=GUEST_MAC_UPDATE_INTERVAL,
        )
        self.status = status
        self.data = {}
        # The guests on the nodes that answered the last read
        self._read: set[tuple[str, int]] = set()
        self._limit = asyncio.Semaphore(GUEST_CONFIG_READS)
        config_entry.async_on_unload(
            self.async_add_listener(self._async_update_connections)
        )

    def _key(self, vmid: int) -> tuple[str, int]:
        """Return the key of a guest."""
        return ("container" if vmid in self.status.container_ids else "vm", vmid)

    async def _async_read(self, key: tuple[str, int], node_name: str) -> list[str]:
        """Read the MACs of a guest; on failure keep those read before, if any."""
        kind, vmid = key
        node = self.status.proxmox.nodes(node_name)
        guest = node.lxc(vmid) if kind == "container" else node.qemu(vmid)
        try:
            async with self._limit:
                return (await guest.config()).macs
        except ProxmoxError as err:
            _LOGGER.debug("Failed to read the config of %s %s: %s", kind, vmid, err)
            return self.data.get(key, [])

    @override
    async def _async_update_data(self) -> dict[tuple[str, int], list[str]]:
        """Read the MACs of the guests on the nodes that answered.

        Guests on other nodes keep theirs, for when a read after their node is
        back fails. Guests the cluster no longer lists at the end of the read,
        also those deleted during it, are dropped.
        """
        guests = self._reachable_guests()
        results = await asyncio.gather(*(self._async_read(*g) for g in guests.items()))
        # A node can go offline during the reads: its guests keep what they had
        reachable = self._reachable_guests()
        read = {
            key: macs
            for (key, node_name), macs in zip(guests.items(), results, strict=True)
            if reachable.get(key) == node_name
        }
        listed = {self._key(vmid) for vmid in self.status.guest_nodes}
        data = {key: macs for key, macs in (self.data | read).items() if key in listed}
        self._read = read.keys() & data.keys()
        return data

    def _reachable_guests(self) -> dict[tuple[str, int], str]:
        """Return the node of each guest on a node that answered."""
        status = self.status
        if not status.last_update_success:
            return {}
        return {
            self._key(vmid): node_name
            for node_name, node_data in status.data.items()
            if node_name not in status.failed_nodes
            for vmid in (*node_data.vms, *node_data.containers)
            if status.guest_nodes.get(vmid) == node_name
        }

    @callback
    def _async_update_connections(self) -> None:
        """Set the MACs as connections of the guests on the nodes that answered.

        A MAC can only be on one device of the entry. It is left out when more
        than one of these guests has it, and waits while another device, like
        that of a guest on an offline node, still has it.
        """
        read = {key: self.data[key] for key in self._read}
        mac_counts = Counter(mac for macs in read.values() for mac in macs)
        registry = dr.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        wanted: list[tuple[dr.DeviceEntry, set[tuple[str, str]]]] = []
        for (kind, vmid), macs in read.items():
            if device := registry.async_get_device_by_identifier(
                (DOMAIN, f"{entry_id}_{kind}_{vmid}"), entry_id
            ):
                connections = {
                    (dr.CONNECTION_NETWORK_MAC, dr.format_mac(mac))
                    for mac in macs
                    if mac_counts[mac] == 1
                }
                wanted.append((device, connections))
        # Remove first, so a MAC that moved to another guest can be added
        for device, connections in wanted:
            if device.connections - connections:
                registry.async_update_device(
                    device.id, new_connections=device.connections & connections
                )
        for device, connections in wanted:
            free = {
                connection
                for connection in connections
                if (
                    owner := registry.async_get_device_by_connection(
                        connection, entry_id
                    )
                )
                is None
                or owner.id == device.id
            }
            if device.connections & connections != free:
                registry.async_update_device(device.id, new_connections=free)


def node_device_info(
    coordinator: ProxmoxStatusCoordinator, node_data: ProxmoxNodeData
) -> dr.DeviceInfo:
    """Return the device info for a Proxmox VE node device."""
    return dr.DeviceInfo(
        identifiers={
            (DOMAIN, f"{coordinator.config_entry.entry_id}_node_{node_data.node.id}")
        },
        name=node_data.node.node,
        model="Node",
        configuration_url=proxmox_node_url(coordinator, node_data.node.node),
    )


def proxmox_base_url(coordinator: ProxmoxStatusCoordinator) -> URL:
    """Return the base URL for the Proxmox VE."""
    data = coordinator.config_entry.data
    return URL.build(
        scheme="https",
        host=data[CONF_HOST],
        port=data[CONF_PORT],
    )


def proxmox_node_url(coordinator: ProxmoxStatusCoordinator, node: str) -> URL:
    """Return the URL of a Proxmox VE node."""
    return proxmox_base_url(coordinator).with_fragment(f"v1:0:=node/{node}")
