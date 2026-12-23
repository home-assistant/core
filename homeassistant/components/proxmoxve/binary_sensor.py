"""Binary sensor to read Proxmox VE data."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from aioproxmox.model.pve import (
    ContainerResource,
    NodeStorageResource,
    OperationalStatus,
    QemuAgentStatus,
    QemuResource,
)

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import STATUS_OK, ProxmoxPermission
from .coordinator import (
    ProxmoxAgentCoordinator,
    ProxmoxConfigEntry,
    ProxmoxNodeData,
    ProxmoxStatusCoordinator,
)
from .entity import (
    ProxmoxContainerEntity,
    ProxmoxNodeEntity,
    ProxmoxStorageEntity,
    ProxmoxVMEntity,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ProxmoxContainerBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Class to hold Proxmox container binary sensor description."""

    state_fn: Callable[[ContainerResource], bool | None]


@dataclass(frozen=True, kw_only=True)
class ProxmoxVMBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Class to hold Proxmox endpoint binary sensor description."""

    state_fn: Callable[[QemuResource], bool | None]


@dataclass(frozen=True, kw_only=True)
class ProxmoxNodeBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Class to hold Proxmox node binary sensor description."""

    state_fn: Callable[[ProxmoxNodeData], bool | None]
    permission: ProxmoxPermission = ProxmoxPermission.SYSAUDIT
    permission_target: str = "nodes"
    uses_node_resources: bool = False


@dataclass(frozen=True, kw_only=True)
class ProxmoxStorageBinarySensorEntityDescription(BinarySensorEntityDescription):
    """Class to hold Proxmox storage binary sensor description."""

    state_fn: Callable[[NodeStorageResource], bool | None]


NODE_SENSORS: tuple[ProxmoxNodeBinarySensorEntityDescription, ...] = (
    ProxmoxNodeBinarySensorEntityDescription(
        key="status",
        translation_key="status",
        state_fn=lambda data: data.node.status == OperationalStatus.ONLINE,
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
        permission=ProxmoxPermission.VMAUDIT,  # PVEVMUsers are allowed this node, through "/vms"
        permission_target="vms",
    ),
    ProxmoxNodeBinarySensorEntityDescription(
        key="node_backup_status",
        translation_key="node_backup_status",
        state_fn=lambda data: bool(
            data.backups and data.backups[0].status != STATUS_OK
        ),
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        uses_node_resources=True,
    ),
)

CONTAINER_SENSORS: tuple[ProxmoxContainerBinarySensorEntityDescription, ...] = (
    ProxmoxContainerBinarySensorEntityDescription(
        key="status",
        translation_key="status",
        state_fn=lambda data: data.status == OperationalStatus.RUNNING,
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

VM_SENSORS: tuple[ProxmoxVMBinarySensorEntityDescription, ...] = (
    ProxmoxVMBinarySensorEntityDescription(
        key="status",
        translation_key="status",
        state_fn=lambda data: data.status == OperationalStatus.RUNNING,
        device_class=BinarySensorDeviceClass.RUNNING,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

GUEST_AGENT_SENSOR = BinarySensorEntityDescription(
    key="guest_agent",
    translation_key="guest_agent",
    device_class=BinarySensorDeviceClass.CONNECTIVITY,
    entity_category=EntityCategory.DIAGNOSTIC,
)

STORAGE_SENSORS: tuple[ProxmoxStorageBinarySensorEntityDescription, ...] = (
    ProxmoxStorageBinarySensorEntityDescription(
        key="storage_active",
        translation_key="storage_active",
        state_fn=lambda data: data.active,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ProxmoxStorageBinarySensorEntityDescription(
        key="storage_enabled",
        translation_key="storage_enabled",
        state_fn=lambda data: data.enabled,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ProxmoxStorageBinarySensorEntityDescription(
        key="storage_shared",
        translation_key="storage_shared",
        state_fn=lambda data: data.shared,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Proxmox VE binary sensors."""
    status_coordinator = entry.runtime_data.status

    def _async_add_new_nodes(nodes: list[ProxmoxNodeData]) -> None:
        """Add new node binary sensors."""

        async_add_entities(
            ProxmoxNodeBinarySensor(status_coordinator, entity_description, node)
            for node in nodes
            for entity_description in NODE_SENSORS
            if status_coordinator.permissions.has_permission(
                f"/{entity_description.permission_target}/{node.node.node}",
                entity_description.permission,
            )
        )

    def _async_add_new_vms(
        vms: list[tuple[ProxmoxNodeData, QemuResource]],
    ) -> None:
        """Add new VM binary sensors."""
        async_add_entities(
            ProxmoxVMBinarySensor(status_coordinator, entity_description, vm, node_data)
            for (node_data, vm) in vms
            for entity_description in VM_SENSORS
        )

    def _async_add_new_containers(
        containers: list[tuple[ProxmoxNodeData, ContainerResource]],
    ) -> None:
        """Add new container binary sensors."""
        async_add_entities(
            ProxmoxContainerBinarySensor(
                status_coordinator, entity_description, container, node_data
            )
            for (node_data, container) in containers
            for entity_description in CONTAINER_SENSORS
        )

    def _async_add_new_storages(
        storages: list[tuple[ProxmoxNodeData, NodeStorageResource]],
    ) -> None:
        """Add new storage binary sensors."""
        async_add_entities(
            ProxmoxStorageBinarySensor(
                status_coordinator, entity_description, storage, node_data
            )
            for (node_data, storage) in storages
            for entity_description in STORAGE_SENSORS
        )

    agent_coordinator = entry.runtime_data.agent

    def _async_add_new_agents(vmids: list[int]) -> None:
        """Add guest agent binary sensors for VMs with a configured agent."""
        entities: list[ProxmoxVMAgentBinarySensor] = []
        for vmid in vmids:
            node_data = status_coordinator.data.get(
                status_coordinator.guest_nodes.get(vmid, "")
            )
            if node_data is None or (vm := node_data.vms.get(vmid)) is None:
                # Gone since the ping, so add it when it is found again
                agent_coordinator.known_agents.discard(vmid)
                continue
            entities.append(
                ProxmoxVMAgentBinarySensor(
                    status_coordinator, agent_coordinator, vm, node_data
                )
            )
        async_add_entities(entities)

    status_coordinator.new_nodes_callbacks.append(_async_add_new_nodes)
    status_coordinator.new_vms_callbacks.append(_async_add_new_vms)
    status_coordinator.new_containers_callbacks.append(_async_add_new_containers)
    status_coordinator.new_storages_callbacks.append(_async_add_new_storages)
    agent_coordinator.new_agents_callbacks.append(_async_add_new_agents)

    _async_add_new_nodes(
        [
            node_data
            for node_data in status_coordinator.data.values()
            if node_data.node.node in status_coordinator.known_nodes
        ]
    )
    _async_add_new_vms(
        [
            (node_data, vm_data)
            for node_data in status_coordinator.data.values()
            for vmid, vm_data in node_data.vms.items()
            if status_coordinator.guest_nodes.get(vmid) == node_data.node.node
        ]
    )
    _async_add_new_containers(
        [
            (node_data, container_data)
            for node_data in status_coordinator.data.values()
            for vmid, container_data in node_data.containers.items()
            if status_coordinator.guest_nodes.get(vmid) == node_data.node.node
        ]
    )
    _async_add_new_agents(list(agent_coordinator.known_agents))
    _async_add_new_storages(
        [
            (node_data, storage_data)
            for node_data in status_coordinator.data.values()
            for storage_id, storage_data in node_data.storages.items()
            if (node_data.node.node, storage_id) in status_coordinator.known_storages
        ]
    )


class ProxmoxNodeBinarySensor(ProxmoxNodeEntity, BinarySensorEntity):
    """A binary sensor for reading Proxmox VE node data."""

    entity_description: ProxmoxNodeBinarySensorEntityDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the binary sensor is on."""
        return self.entity_description.state_fn(self.coordinator.data[self.device_name])

    @property
    @override
    def available(self) -> bool:
        """Return if the binary sensor is available."""
        if not self.entity_description.uses_node_resources:
            return super().available
        # The resources of an offline or failed node are not fetched
        return (
            super().available
            and self.device_name not in self.coordinator.failed_nodes
            and self.coordinator.data[self.device_name].node.status
            == OperationalStatus.ONLINE
        )


class ProxmoxVMBinarySensor(ProxmoxVMEntity, BinarySensorEntity):
    """Representation of a Proxmox VM binary sensor."""

    entity_description: ProxmoxVMBinarySensorEntityDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the binary sensor is on."""
        return self.entity_description.state_fn(self.vm_data)


class ProxmoxVMAgentBinarySensor(ProxmoxVMEntity, BinarySensorEntity):
    """Whether the QEMU guest agent of a VM responds.

    Off while the VM runs but its agent does not answer, which is how a hung
    guest shows; unavailable while the VM is stopped.
    """

    def __init__(
        self,
        coordinator: ProxmoxStatusCoordinator,
        agent_coordinator: ProxmoxAgentCoordinator,
        vm_data: QemuResource,
        node_data: ProxmoxNodeData,
    ) -> None:
        """Initialize the guest agent binary sensor."""
        super().__init__(coordinator, GUEST_AGENT_SENSOR, vm_data, node_data)
        self.agent_coordinator = agent_coordinator

    @override
    async def async_added_to_hass(self) -> None:
        """Also update when the guest agent was pinged."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.agent_coordinator.async_add_listener(self._handle_coordinator_update)
        )

    @property
    def _agent_status(self) -> QemuAgentStatus | None:
        """Return how the guest agent answered the last ping."""
        return (self.agent_coordinator.data or {}).get(self.device_id)

    @property
    @override
    def available(self) -> bool:
        """Return if the guest agent was pinged with a running VM."""
        return (
            super().available
            and self.agent_coordinator.last_update_success
            and self._agent_status
            in (QemuAgentStatus.RESPONDING, QemuAgentStatus.NOT_RUNNING)
        )

    @property
    @override
    def is_on(self) -> bool:
        """Return true if the guest agent responds."""
        return self._agent_status == QemuAgentStatus.RESPONDING


class ProxmoxContainerBinarySensor(ProxmoxContainerEntity, BinarySensorEntity):
    """Representation of a Proxmox Container binary sensor."""

    entity_description: ProxmoxContainerBinarySensorEntityDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the binary sensor is on."""
        return self.entity_description.state_fn(self.container_data)


class ProxmoxStorageBinarySensor(ProxmoxStorageEntity, BinarySensorEntity):
    """Representation of a Proxmox Storage binary sensor."""

    entity_description: ProxmoxStorageBinarySensorEntityDescription

    @property
    @override
    def is_on(self) -> bool | None:
        """Return true if the binary sensor is on."""
        return self.entity_description.state_fn(self.storage_data)
