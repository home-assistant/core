"""Button platform for Proxmox VE."""

from abc import abstractmethod
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, override

from aioproxmox.exceptions import (
    ProxmoxAPIError,
    ProxmoxAuthError,
    ProxmoxConnectionError,
    ProxmoxSSLError,
    ProxmoxTimeoutError,
)
from aioproxmox.model.pve import ContainerResource, QemuResource
from aioproxmox.privileges import Check, Privileges, required_privileges

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import ProxmoxConfigEntry, ProxmoxNodeData, ProxmoxStatusCoordinator
from .entity import ProxmoxContainerEntity, ProxmoxNodeEntity, ProxmoxVMEntity
from .helpers import has_privileges

PARALLEL_UPDATES = 1

NODE_POWER_CHECK = required_privileges("POST", "nodes/{node}/status")
# For all guests of a node. No ACL exists on this path, so what /vms propagates counts
ALL_GUESTS_POWER_CHECK = Check((Privileges("/vms/{node}", ("VM.PowerMgmt",)),))


@dataclass(frozen=True, kw_only=True)
class ProxmoxNodeButtonNodeEntityDescription(ButtonEntityDescription):
    """Class to hold Proxmox node button description."""

    press_action: Callable[[ProxmoxStatusCoordinator, str], Coroutine[Any, Any, Any]]
    check: Check | None


@dataclass(frozen=True, kw_only=True)
class ProxmoxVMButtonEntityDescription(ButtonEntityDescription):
    """Class to hold Proxmox VM button description."""

    press_action: Callable[
        [ProxmoxStatusCoordinator, str, int], Coroutine[Any, Any, Any]
    ]
    check: Check | None


@dataclass(frozen=True, kw_only=True)
class ProxmoxContainerButtonEntityDescription(ButtonEntityDescription):
    """Class to hold Proxmox container button description."""

    press_action: Callable[
        [ProxmoxStatusCoordinator, str, int], Coroutine[Any, Any, Any]
    ]
    check: Check | None


NODE_BUTTONS: tuple[ProxmoxNodeButtonNodeEntityDescription, ...] = (
    ProxmoxNodeButtonNodeEntityDescription(
        key="reboot",
        press_action=lambda coordinator, node: coordinator.proxmox.nodes(node).reboot(),
        check=NODE_POWER_CHECK,
        entity_category=EntityCategory.CONFIG,
        device_class=ButtonDeviceClass.RESTART,
    ),
    ProxmoxNodeButtonNodeEntityDescription(
        key="shutdown",
        translation_key="shutdown",
        press_action=lambda coordinator, node: coordinator.proxmox.nodes(
            node
        ).shutdown(),
        check=NODE_POWER_CHECK,
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxNodeButtonNodeEntityDescription(
        key="start_all",
        translation_key="start_all",
        check=ALL_GUESTS_POWER_CHECK,
        press_action=lambda coordinator, node: coordinator.proxmox.nodes(
            node
        ).startall(),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxNodeButtonNodeEntityDescription(
        key="stop_all",
        translation_key="stop_all",
        check=ALL_GUESTS_POWER_CHECK,
        press_action=lambda coordinator, node: coordinator.proxmox.nodes(
            node
        ).stopall(),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxNodeButtonNodeEntityDescription(
        key="suspend_all",
        translation_key="suspend_all",
        check=ALL_GUESTS_POWER_CHECK,
        press_action=lambda coordinator, node: coordinator.proxmox.nodes(
            node
        ).suspendall(),
        entity_category=EntityCategory.CONFIG,
    ),
)

VM_BUTTONS: tuple[ProxmoxVMButtonEntityDescription, ...] = (
    ProxmoxVMButtonEntityDescription(
        key="start",
        translation_key="start",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).qemu(vmid).status.start()
        ),
        check=required_privileges("POST", "nodes/{node}/qemu/{vmid}/status/start"),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxVMButtonEntityDescription(
        key="stop",
        translation_key="stop",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).qemu(vmid).status.stop()
        ),
        check=required_privileges("POST", "nodes/{node}/qemu/{vmid}/status/stop"),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxVMButtonEntityDescription(
        key="restart",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).qemu(vmid).status.reboot()
        ),
        check=required_privileges("POST", "nodes/{node}/qemu/{vmid}/status/reboot"),
        entity_category=EntityCategory.CONFIG,
        device_class=ButtonDeviceClass.RESTART,
    ),
    ProxmoxVMButtonEntityDescription(
        key="pause",
        translation_key="pause",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).qemu(vmid).status.suspend()
        ),
        check=required_privileges("POST", "nodes/{node}/qemu/{vmid}/status/suspend"),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxVMButtonEntityDescription(
        key="hibernate",
        translation_key="hibernate",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).qemu(vmid).status.suspend(todisk=1)
        ),
        check=required_privileges("POST", "nodes/{node}/qemu/{vmid}/status/suspend"),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxVMButtonEntityDescription(
        key="resume",
        translation_key="resume",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).qemu(vmid).status.resume()
        ),
        check=required_privileges("POST", "nodes/{node}/qemu/{vmid}/status/resume"),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxVMButtonEntityDescription(
        key="reset",
        translation_key="reset",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).qemu(vmid).status.reset()
        ),
        check=required_privileges("POST", "nodes/{node}/qemu/{vmid}/status/reset"),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxVMButtonEntityDescription(
        key="shutdown",
        translation_key="shutdown",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).qemu(vmid).status.shutdown()
        ),
        check=required_privileges("POST", "nodes/{node}/qemu/{vmid}/status/shutdown"),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxVMButtonEntityDescription(
        key="snapshot_create",
        translation_key="snapshot_create",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node)
            .qemu(vmid)
            .status.snapshot(
                snap_name=f"homeassistant_snapshot_{dt_util.utcnow().strftime('%Y%m%d%H%M%S')}",
                snap_state=False,
            )
        ),
        check=required_privileges("POST", "nodes/{node}/qemu/{vmid}/snapshot"),
        entity_category=EntityCategory.CONFIG,
    ),
)

CONTAINER_BUTTONS: tuple[ProxmoxContainerButtonEntityDescription, ...] = (
    ProxmoxContainerButtonEntityDescription(
        key="start",
        translation_key="start",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).lxc(vmid).status.start()
        ),
        check=required_privileges("POST", "nodes/{node}/lxc/{vmid}/status/start"),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxContainerButtonEntityDescription(
        key="stop",
        translation_key="stop",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).lxc(vmid).status.stop()
        ),
        check=required_privileges("POST", "nodes/{node}/lxc/{vmid}/status/stop"),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxContainerButtonEntityDescription(
        key="restart",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).lxc(vmid).status.reboot()
        ),
        check=required_privileges("POST", "nodes/{node}/lxc/{vmid}/status/reboot"),
        entity_category=EntityCategory.CONFIG,
        device_class=ButtonDeviceClass.RESTART,
    ),
    ProxmoxContainerButtonEntityDescription(
        key="shutdown",
        translation_key="shutdown",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node).lxc(vmid).status.shutdown()
        ),
        check=required_privileges("POST", "nodes/{node}/lxc/{vmid}/status/shutdown"),
        entity_category=EntityCategory.CONFIG,
    ),
    ProxmoxContainerButtonEntityDescription(
        key="snapshot_create",
        translation_key="snapshot_create",
        press_action=lambda coordinator, node, vmid: (
            coordinator.proxmox.nodes(node)
            .lxc(vmid)
            .status.snapshot(
                snap_name=f"homeassistant_snapshot_{dt_util.utcnow().strftime('%Y%m%d%H%M%S')}"
            )
        ),
        check=required_privileges("POST", "nodes/{node}/lxc/{vmid}/snapshot"),
        entity_category=EntityCategory.CONFIG,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ProxmoxConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up ProxmoxVE buttons."""
    status_coordinator = entry.runtime_data.status

    def _async_add_new_nodes(nodes: list[ProxmoxNodeData]) -> None:
        """Add new node buttons."""
        async_add_entities(
            ProxmoxNodeButtonEntity(status_coordinator, entity_description, node)
            for node in nodes
            for entity_description in NODE_BUTTONS
            if has_privileges(
                status_coordinator.permissions,
                entity_description.check,
                node=node.node.node,
            )
        )

    def _async_add_new_vms(
        vms: list[tuple[ProxmoxNodeData, QemuResource]],
    ) -> None:
        """Add new VM buttons."""
        async_add_entities(
            ProxmoxVMButtonEntity(status_coordinator, entity_description, vm, node_data)
            for (node_data, vm) in vms
            for entity_description in VM_BUTTONS
            if has_privileges(
                status_coordinator.permissions,
                entity_description.check,
                node=node_data.node.node,
                vmid=vm.vmid,
            )
        )

    def _async_add_new_containers(
        containers: list[tuple[ProxmoxNodeData, ContainerResource]],
    ) -> None:
        """Add new container buttons."""
        async_add_entities(
            ProxmoxContainerButtonEntity(
                status_coordinator, entity_description, container, node_data
            )
            for (node_data, container) in containers
            for entity_description in CONTAINER_BUTTONS
            if has_privileges(
                status_coordinator.permissions,
                entity_description.check,
                node=node_data.node.node,
                vmid=container.vmid,
            )
        )

    status_coordinator.new_nodes_callbacks.append(_async_add_new_nodes)
    status_coordinator.new_vms_callbacks.append(_async_add_new_vms)
    status_coordinator.new_containers_callbacks.append(_async_add_new_containers)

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


class ProxmoxBaseButton(ButtonEntity):
    """Common base for Proxmox buttons.

    Ensures the async_press logic isn't duplicated.
    """

    entity_description: ButtonEntityDescription
    coordinator: ProxmoxStatusCoordinator

    @abstractmethod
    async def _async_press_call(self) -> None:
        """Abstract method used per Proxmox button class."""

    @override
    async def async_press(self) -> None:
        """Trigger the Proxmox button press service."""
        try:
            await self._async_press_call()
        except ProxmoxAuthError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_auth",
            ) from err
        except ProxmoxSSLError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="ssl_error",
            ) from err
        except ProxmoxTimeoutError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="timeout_connect",
            ) from err
        except ProxmoxConnectionError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
            ) from err
        except ProxmoxAPIError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="api_error_details",
            ) from err


class ProxmoxNodeButtonEntity(ProxmoxNodeEntity, ProxmoxBaseButton):
    """Represents a Proxmox Node button entity."""

    entity_description: ProxmoxNodeButtonNodeEntityDescription

    @override
    async def _async_press_call(self) -> None:
        """Execute the node button action."""
        await self.entity_description.press_action(
            self.coordinator, self._node_data.node.node
        )


class ProxmoxVMButtonEntity(ProxmoxVMEntity, ProxmoxBaseButton):
    """Represents a Proxmox VM button entity."""

    entity_description: ProxmoxVMButtonEntityDescription

    @override
    async def _async_press_call(self) -> None:
        """Execute the VM button action."""
        await self.entity_description.press_action(
            self.coordinator, self._node_name, self.device_id
        )


class ProxmoxContainerButtonEntity(ProxmoxContainerEntity, ProxmoxBaseButton):
    """Represents a Proxmox Container button entity."""

    entity_description: ProxmoxContainerButtonEntityDescription

    @override
    async def _async_press_call(self) -> None:
        """Execute the container button action."""
        await self.entity_description.press_action(
            self.coordinator, self._node_name, self.device_id
        )
