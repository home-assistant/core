"""Proxmox parent entity class."""

from typing import Any, override

from aioproxmox.model.pve import ContainerResource, NodeStorageResource, QemuResource

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import (
    ChildDeviceInfo,
    DeviceEntryType,
    DeviceInfo,
)
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import (
    ProxmoxNodeData,
    ProxmoxStatusCoordinator,
    node_device_info,
    proxmox_base_url,
)


class ProxmoxCoordinatorEntity(CoordinatorEntity[ProxmoxStatusCoordinator]):
    """Base class for Proxmox entities."""

    _attr_has_entity_name = True


class ProxmoxNodeEntity(ProxmoxCoordinatorEntity):
    """Represents any entity created for a Proxmox VE node."""

    def __init__(
        self,
        coordinator: ProxmoxStatusCoordinator,
        entity_description: EntityDescription,
        node_data: ProxmoxNodeData,
        context: Any = None,
    ) -> None:
        """Initialize the Proxmox node entity."""
        super().__init__(coordinator, context)
        self._node_data = node_data
        self.device_id = node_data.node.id
        self.device_name = node_data.node.node
        self.entity_description = entity_description
        self._attr_device_info = node_device_info(coordinator, node_data)

        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}"
            f"_{node_data.node.id}"
            f"_{entity_description.key}"
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the device is available."""
        return super().available and self.device_name in self.coordinator.data


class ProxmoxStorageEntity(ProxmoxCoordinatorEntity):
    """Represents a Storage entity."""

    def __init__(
        self,
        coordinator: ProxmoxStatusCoordinator,
        entity_description: EntityDescription,
        storage_data: NodeStorageResource,
        node_data: ProxmoxNodeData,
    ) -> None:
        """Initialize the Proxmox Storage entity."""
        super().__init__(coordinator)
        self.entity_description = entity_description
        self._storage_data = storage_data
        self._node_name = node_data.node.node
        self.device_id = storage_data.storage
        self.device_name = storage_data.storage

        entry_id = coordinator.config_entry.entry_id
        node_device_id = dr.async_get_device_id_by_identifier(
            coordinator.hass,
            (DOMAIN, f"{entry_id}_node_{node_data.node.id}"),
            config_entry_id=entry_id,
        )
        name = f"Storage ({self.device_name})"
        if storage_data.shared:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"{entry_id}_storage_{self.device_id}")},
                name=name,
                model="Storage",
                configuration_url=proxmox_base_url(coordinator).with_fragment(
                    f"v1:0:=storage/{self._node_name}/{storage_data.storage}"
                ),
                via_device_id=node_device_id,
                entry_type=DeviceEntryType.SERVICE,
            )
        else:
            # Nodes can have a local storage of the same name
            self._attr_device_info = ChildDeviceInfo(
                identifiers={
                    (DOMAIN, f"{entry_id}_storage_{self._node_name}/{self.device_id}")
                },
                name=name,
                parent_device_id=node_device_id,
            )

        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}"
            f"_{self._node_name}_{self.device_id}"
            f"_{entity_description.key}"
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the device is available."""
        return (
            super().available
            and self._node_name in self.coordinator.data
            and self._node_name not in self.coordinator.failed_nodes
            and self.device_id in self.coordinator.data[self._node_name].storages
        )

    @property
    def storage_data(self) -> NodeStorageResource:
        """Return the Storage data."""
        return self.coordinator.data[self._node_name].storages[self.device_id]


class ProxmoxVMEntity(ProxmoxCoordinatorEntity):
    """Represents a VM entity."""

    def __init__(
        self,
        coordinator: ProxmoxStatusCoordinator,
        entity_description: EntityDescription,
        vm_data: QemuResource,
        node_data: ProxmoxNodeData,
    ) -> None:
        """Initialize the Proxmox VM entity."""
        super().__init__(coordinator)
        self.entity_description = entity_description
        self._vm_data = vm_data
        self.device_id = vm_data.vmid
        self.device_name = vm_data.name

        self._attr_device_info = DeviceInfo(
            identifiers={
                (DOMAIN, f"{coordinator.config_entry.entry_id}_vm_{self.device_id}")
            },
            name=self.device_name,
            model="VM",
            configuration_url=proxmox_base_url(coordinator).with_fragment(
                f"v1:0:=qemu/{vm_data.vmid}"
            ),
            via_device_id=dr.async_get_device_id_by_identifier(
                coordinator.hass,
                (
                    DOMAIN,
                    f"{coordinator.config_entry.entry_id}_node_{node_data.node.id}",
                ),
                config_entry_id=coordinator.config_entry.entry_id,
            ),
            entry_type=DeviceEntryType.SERVICE,
        )

        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}"
            f"_{self.device_id}_{entity_description.key}"
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the device is available."""
        return (
            super().available
            and self.device_id in self.coordinator.guest_nodes
            and self._node_name in self.coordinator.data
            and self._node_name not in self.coordinator.failed_nodes
            and self.device_id in self.coordinator.data[self._node_name].vms
        )

    @property
    def _node_name(self) -> str:
        """Return the node the VM runs on."""
        return self.coordinator.guest_nodes[self.device_id]

    @property
    def vm_data(self) -> QemuResource:
        """Return the VM data."""
        return self.coordinator.data[self._node_name].vms[self.device_id]


class ProxmoxContainerEntity(ProxmoxCoordinatorEntity):
    """Represents a Container entity."""

    def __init__(
        self,
        coordinator: ProxmoxStatusCoordinator,
        entity_description: EntityDescription,
        container_data: ContainerResource,
        node_data: ProxmoxNodeData,
    ) -> None:
        """Initialize the Proxmox Container entity."""
        super().__init__(coordinator)
        self.entity_description = entity_description
        self._container_data = container_data
        self.device_id = container_data.vmid
        self.device_name = container_data.name

        self._attr_device_info = DeviceInfo(
            identifiers={
                (
                    DOMAIN,
                    f"{coordinator.config_entry.entry_id}_container_{self.device_id}",
                )
            },
            name=self.device_name,
            model="Container",
            configuration_url=proxmox_base_url(coordinator).with_fragment(
                f"v1:0:=lxc/{container_data.vmid}"
            ),
            via_device_id=dr.async_get_device_id_by_identifier(
                coordinator.hass,
                (
                    DOMAIN,
                    f"{coordinator.config_entry.entry_id}_node_{node_data.node.id}",
                ),
                config_entry_id=coordinator.config_entry.entry_id,
            ),
            entry_type=DeviceEntryType.SERVICE,
        )

        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}"
            f"_{self.device_id}_{entity_description.key}"
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the device is available."""
        return (
            super().available
            and self.device_id in self.coordinator.guest_nodes
            and self._node_name in self.coordinator.data
            and self._node_name not in self.coordinator.failed_nodes
            and self.device_id in self.coordinator.data[self._node_name].containers
        )

    @property
    def _node_name(self) -> str:
        """Return the node the container runs on."""
        return self.coordinator.guest_nodes[self.device_id]

    @property
    def container_data(self) -> ContainerResource:
        """Return the Container data."""
        return self.coordinator.data[self._node_name].containers[self.device_id]
