"""Binary sensor to read Proxmox VE data."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import override

from aioproxmox.model.pve import (
    ContainerResource,
    NodeStorageResource,
    OperationalStatus,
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
from .coordinator import ProxmoxConfigEntry, ProxmoxNodeData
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

    status_coordinator.new_nodes_callbacks.append(_async_add_new_nodes)
    status_coordinator.new_vms_callbacks.append(_async_add_new_vms)
    status_coordinator.new_containers_callbacks.append(_async_add_new_containers)
    status_coordinator.new_storages_callbacks.append(_async_add_new_storages)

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
