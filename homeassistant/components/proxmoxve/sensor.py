"""Sensor platform for Proxmox VE integration."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import override

from aioproxmox.model.pve import (
    ContainerResource,
    NodeStorageResource,
    OperationalStatus,
    QemuResource,
)

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfInformation,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .const import ProxmoxPermission
from .coordinator import NetworkRateContext, ProxmoxConfigEntry, ProxmoxNodeData
from .entity import (
    ProxmoxContainerEntity,
    ProxmoxNodeEntity,
    ProxmoxStorageEntity,
    ProxmoxVMEntity,
)

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class ProxmoxNodeSensorEntityDescription(SensorEntityDescription):
    """Class to hold Proxmox node sensor description."""

    value_fn: Callable[[ProxmoxNodeData], StateType | datetime]
    permission: ProxmoxPermission = ProxmoxPermission.SYSAUDIT
    permission_target: str = "nodes"
    requires_online_node: bool = True
    uses_node_resources: bool = False
    uses_network_rate: bool = False


@dataclass(frozen=True, kw_only=True)
class ProxmoxVMSensorEntityDescription(SensorEntityDescription):
    """Class to hold Proxmox VM sensor description."""

    value_fn: Callable[[QemuResource], StateType | datetime]


@dataclass(frozen=True, kw_only=True)
class ProxmoxContainerSensorEntityDescription(SensorEntityDescription):
    """Class to hold Proxmox container sensor description."""

    value_fn: Callable[[ContainerResource], StateType | datetime]


@dataclass(frozen=True, kw_only=True)
class ProxmoxStorageSensorEntityDescription(SensorEntityDescription):
    """Class to hold Proxmox storage sensor description."""

    value_fn: Callable[[NodeStorageResource], StateType]


NODE_SENSORS: tuple[ProxmoxNodeSensorEntityDescription, ...] = (
    ProxmoxNodeSensorEntityDescription(
        key="node_cpu",
        translation_key="node_cpu",
        value_fn=lambda data: (
            data.node.cpu * 100 if data.node.cpu is not None else None
        ),
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_max_cpu",
        translation_key="node_max_cpu",
        value_fn=lambda data: data.node.maxcpu,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_disk",
        translation_key="node_disk",
        value_fn=lambda data: data.node.disk,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_max_disk",
        translation_key="node_max_disk",
        value_fn=lambda data: data.node.maxdisk,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_memory",
        translation_key="node_memory",
        value_fn=lambda data: data.node.mem,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_max_memory",
        translation_key="node_max_memory",
        value_fn=lambda data: data.node.maxmem,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_memory_percentage",
        translation_key="node_memory_percentage",
        value_fn=lambda data: (
            data.node.mem / data.node.maxmem * 100
            if data.node.mem is not None and data.node.maxmem
            else None
        ),
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_network_in",
        translation_key="node_network_in",
        value_fn=lambda data: data.network_in,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        uses_node_resources=True,
        uses_network_rate=True,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_network_out",
        translation_key="node_network_out",
        value_fn=lambda data: data.network_out,
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        uses_node_resources=True,
        uses_network_rate=True,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_uptime",
        value_fn=(
            lambda data: (
                (dt_util.utcnow() - timedelta(seconds=data.node.uptime))
                if data.node.uptime is not None
                else None
            )
        ),
        device_class=SensorDeviceClass.UPTIME,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_status",
        translation_key="node_status",
        value_fn=lambda data: data.node.status,
        device_class=SensorDeviceClass.ENUM,
        options=["online", "offline", "unknown"],
        permission=ProxmoxPermission.VMAUDIT,
        permission_target="vms",
        requires_online_node=False,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_backup_last_backup",
        translation_key="node_backup_last_backup",
        value_fn=lambda data: (
            dt_util.utc_from_timestamp(data.backups[0].endtime)
            if data.backups and data.backups[0].endtime is not None
            else None
        ),
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        uses_node_resources=True,
    ),
    ProxmoxNodeSensorEntityDescription(
        key="node_backup_duration",
        translation_key="node_backup_duration",
        value_fn=lambda data: (
            data.backups[0].endtime - data.backups[0].starttime
            if data.backups and data.backups[0].endtime is not None
            else None
        ),
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.MINUTES,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        uses_node_resources=True,
    ),
)

VM_SENSORS: tuple[ProxmoxVMSensorEntityDescription, ...] = (
    ProxmoxVMSensorEntityDescription(
        key="vm_max_cpu",
        translation_key="vm_max_cpu",
        value_fn=lambda data: data.cpus,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxVMSensorEntityDescription(
        key="vm_cpu",
        translation_key="vm_cpu",
        value_fn=lambda data: data.cpu * 100,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxVMSensorEntityDescription(
        key="vm_memory",
        translation_key="vm_memory",
        value_fn=lambda data: data.mem,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxVMSensorEntityDescription(
        key="vm_max_memory",
        translation_key="vm_max_memory",
        value_fn=lambda data: data.maxmem,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxVMSensorEntityDescription(
        key="vm_memory_percentage",
        translation_key="vm_memory_percentage",
        value_fn=lambda data: data.mem / data.maxmem * 100,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxVMSensorEntityDescription(
        key="vm_uptime",
        value_fn=lambda data: (
            dt_util.utcnow() - timedelta(seconds=data.uptime)
            if data.status is OperationalStatus.RUNNING and data.uptime
            else None
        ),
        device_class=SensorDeviceClass.UPTIME,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ProxmoxVMSensorEntityDescription(
        key="vm_disk",
        translation_key="vm_disk",
        value_fn=lambda data: data.disk,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxVMSensorEntityDescription(
        key="vm_max_disk",
        translation_key="vm_max_disk",
        value_fn=lambda data: data.maxdisk,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxVMSensorEntityDescription(
        key="vm_status",
        translation_key="vm_status",
        value_fn=lambda data: data.status,
        device_class=SensorDeviceClass.ENUM,
        options=["running", "stopped", "suspended"],
    ),
    ProxmoxVMSensorEntityDescription(
        key="vm_netin",
        translation_key="vm_netin",
        value_fn=lambda data: data.netin,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
    ),
    ProxmoxVMSensorEntityDescription(
        key="vm_netout",
        translation_key="vm_netout",
        value_fn=lambda data: data.netout,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
    ),
)

CONTAINER_SENSORS: tuple[ProxmoxContainerSensorEntityDescription, ...] = (
    ProxmoxContainerSensorEntityDescription(
        key="container_max_cpu",
        translation_key="container_max_cpu",
        value_fn=lambda data: data.cpus,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_cpu",
        translation_key="container_cpu",
        value_fn=lambda data: data.cpu * 100,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_memory",
        translation_key="container_memory",
        value_fn=lambda data: data.mem,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_max_memory",
        translation_key="container_max_memory",
        value_fn=lambda data: data.maxmem,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_memory_percentage",
        translation_key="container_memory_percentage",
        value_fn=lambda data: data.mem / data.maxmem * 100,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_swap",
        translation_key="container_swap",
        value_fn=lambda data: data.swap,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_max_swap",
        translation_key="container_max_swap",
        value_fn=lambda data: data.maxswap,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_swap_percentage",
        translation_key="container_swap_percentage",
        value_fn=lambda data: data.swap / data.maxswap * 100 if data.maxswap else None,
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_uptime",
        value_fn=lambda data: (
            dt_util.utcnow() - timedelta(seconds=data.uptime)
            if data.status is OperationalStatus.RUNNING and data.uptime
            else None
        ),
        device_class=SensorDeviceClass.UPTIME,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_disk",
        translation_key="container_disk",
        value_fn=lambda data: data.disk,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_max_disk",
        translation_key="container_max_disk",
        value_fn=lambda data: data.maxdisk,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_status",
        translation_key="container_status",
        value_fn=lambda data: data.status,
        device_class=SensorDeviceClass.ENUM,
        options=["running", "stopped", "suspended"],
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_netin",
        translation_key="container_netin",
        value_fn=lambda data: data.netin,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
    ),
    ProxmoxContainerSensorEntityDescription(
        key="container_netout",
        translation_key="container_netout",
        value_fn=lambda data: data.netout,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.TOTAL_INCREASING,
        entity_registry_enabled_default=False,
    ),
)

STORAGE_SENSORS: tuple[ProxmoxStorageSensorEntityDescription, ...] = (
    ProxmoxStorageSensorEntityDescription(
        key="storage_used",
        translation_key="storage_used",
        value_fn=lambda data: data.used,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxStorageSensorEntityDescription(
        key="storage_total",
        translation_key="storage_total",
        value_fn=lambda data: data.total,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxStorageSensorEntityDescription(
        key="storage_available",
        translation_key="storage_available",
        value_fn=lambda data: data.avail,
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    ProxmoxStorageSensorEntityDescription(
        key="storage_used_percentage",
        translation_key="storage_used_percentage",
        value_fn=lambda data: (
            round(value * 100, 1) if (value := data.used_fraction) is not None else None
        ),
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Proxmox VE sensors."""
    status_coordinator = entry.runtime_data.status

    def _async_add_new_nodes(nodes: list[ProxmoxNodeData]) -> None:
        """Add new node sensors."""
        async_add_entities(
            ProxmoxNodeSensor(
                status_coordinator,
                entity_description,
                node,
                context=NetworkRateContext(node.node.node)
                if entity_description.uses_network_rate
                else None,
            )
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
        """Add new VM sensors."""
        async_add_entities(
            ProxmoxVMSensor(status_coordinator, entity_description, vm, node_data)
            for (node_data, vm) in vms
            for entity_description in VM_SENSORS
        )

    def _async_add_new_containers(
        containers: list[tuple[ProxmoxNodeData, ContainerResource]],
    ) -> None:
        """Add new container sensors."""
        async_add_entities(
            ProxmoxContainerSensor(
                status_coordinator, entity_description, container, node_data
            )
            for (node_data, container) in containers
            for entity_description in CONTAINER_SENSORS
        )

    def _async_add_new_storages(
        storages: list[tuple[ProxmoxNodeData, NodeStorageResource]],
    ) -> None:
        """Add new storage sensors."""
        async_add_entities(
            ProxmoxStorageSensor(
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
            for storage_name, storage_data in node_data.storages.items()
            if (node_data.node.node, storage_name) in status_coordinator.known_storages
        ]
    )


class ProxmoxNodeSensor(ProxmoxNodeEntity, SensorEntity):
    """Representation of a Proxmox VE node sensor."""

    entity_description: ProxmoxNodeSensorEntityDescription

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return the native value of the sensor."""
        return self.entity_description.value_fn(self.coordinator.data[self.device_name])

    @property
    @override
    def available(self) -> bool:
        """Return if the sensor is available."""
        if (
            self.entity_description.uses_node_resources
            and self.device_name in self.coordinator.failed_nodes
        ) or (
            self.entity_description.uses_network_rate
            and self.device_name in self.coordinator.failed_network_rate_nodes
        ):
            return False
        if not self.entity_description.requires_online_node:
            return super().available

        return (
            super().available
            and self.coordinator.data[self.device_name].node.status
            == OperationalStatus.ONLINE
        )


class ProxmoxVMSensor(ProxmoxVMEntity, SensorEntity):
    """Represents a Proxmox VE VM sensor."""

    entity_description: ProxmoxVMSensorEntityDescription

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return the native value of the sensor."""
        return self.entity_description.value_fn(self.vm_data)


class ProxmoxContainerSensor(ProxmoxContainerEntity, SensorEntity):
    """Represents a Proxmox VE container sensor."""

    entity_description: ProxmoxContainerSensorEntityDescription

    @property
    @override
    def native_value(self) -> StateType | datetime:
        """Return the native value of the sensor."""
        return self.entity_description.value_fn(self.container_data)


class ProxmoxStorageSensor(ProxmoxStorageEntity, SensorEntity):
    """Represents a Proxmox VE storage sensor."""

    entity_description: ProxmoxStorageSensorEntityDescription

    @property
    @override
    def native_value(self) -> StateType:
        """Return the native value of the sensor."""
        return self.entity_description.value_fn(self.storage_data)
