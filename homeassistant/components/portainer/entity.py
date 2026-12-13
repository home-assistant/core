"""Base class for Portainer entities."""

from typing import TYPE_CHECKING, Any, override

from pyportainer.models.docker import DockerVolume
from yarl import URL

from homeassistant.const import CONF_URL
from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_NAME, DOMAIN
from .coordinator import (
    PortainerContainerData,
    PortainerCoordinator,
    PortainerCoordinatorData,
    PortainerDockerDiskSpaceCoordinator,
    PortainerStackData,
    PortainerSystemVersionCoordinator,
    PortainerVolumeData,
)
from .util import sanitize_container_name


class PortainerCoordinatorEntity(CoordinatorEntity[PortainerCoordinator]):
    """Base class for Portainer entities."""

    _attr_has_entity_name = True


class PortainerDockerDiskSpaceCoordinatorEntity(
    CoordinatorEntity[PortainerDockerDiskSpaceCoordinator]
):
    """Base class for Portainer entities using the Docker disk space coordinator."""

    _attr_has_entity_name = True
    _attr_entity_registry_enabled_default = False
    endpoint_id: int

    @override
    async def async_added_to_hass(self) -> None:
        """Let the coordinator fetch this entity's endpoint."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_endpoint_entity(self.endpoint_id)
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the endpoint has disk space data."""
        return (
            super().available
            and self.coordinator.data is not None
            and self.endpoint_id in self.coordinator.data
        )


class PortainerServerEntity(CoordinatorEntity[PortainerSystemVersionCoordinator]):
    """Base implementation for the Portainer server itself."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: PortainerSystemVersionCoordinator,
        entity_description: EntityDescription,
    ) -> None:
        """Initialize a Portainer server entity."""
        super().__init__(coordinator)
        self.entity_description = entity_description
        entry = coordinator.config_entry
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            configuration_url=URL(entry.data[CONF_URL]),
            manufacturer=DEFAULT_NAME,
            model="Server",
            name=entry.title,
            entry_type=DeviceEntryType.SERVICE,
        )
        self._attr_unique_id = f"{entry.entry_id}_{entity_description.key}"

    @property
    @override
    def available(self) -> bool:
        """Return if the server data has been fetched."""
        return super().available and self.coordinator.data is not None


class PortainerEndpointEntity(PortainerCoordinatorEntity):
    """Base implementation for Portainer endpoint."""

    def __init__(
        self,
        coordinator: PortainerCoordinator,
        entity_description: EntityDescription,
        device_info: PortainerCoordinatorData,
    ) -> None:
        """Initialize a Portainer endpoint."""
        super().__init__(coordinator)
        self.entity_description = entity_description
        self._device_info = device_info
        self.device_id = device_info.endpoint.id
        self._attr_device_info = DeviceInfo(
            identifiers={
                (DOMAIN, f"{coordinator.config_entry.entry_id}_{self.device_id}")
            },
            configuration_url=URL(
                f"{coordinator.config_entry.data[CONF_URL]}#!/{self.device_id}/docker/dashboard"
            ),
            manufacturer=DEFAULT_NAME,
            model="Endpoint",
            name=device_info.endpoint.name,
            entry_type=DeviceEntryType.SERVICE,
        )
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}"
            f"_{device_info.id}_{entity_description.key}"
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the device is available."""
        return super().available and self.device_id in self.coordinator.data


class PortainerContainerEntity(PortainerCoordinatorEntity):
    """Base implementation for Portainer container."""

    def __init__(
        self,
        coordinator: PortainerCoordinator,
        entity_description: EntityDescription,
        device_info: PortainerContainerData,
        via_device: PortainerCoordinatorData,
    ) -> None:
        """Initialize a Portainer container."""
        super().__init__(coordinator)
        self.entity_description = entity_description
        self._device_info = device_info
        self.device_id = self._device_info.container.id
        self.endpoint_id = via_device.endpoint.id

        # Container ID's are ephemeral, so use the container name for the unique ID
        # The first one, should always be unique, it's fine if users have aliases
        # According to Docker's API docs, the first name is unique
        names = self._device_info.container.names
        if TYPE_CHECKING:
            assert names is not None
        self.device_name = sanitize_container_name(names[0])

        self._attr_device_info = DeviceInfo(
            identifiers={
                (
                    DOMAIN,
                    f"{self.coordinator.config_entry.entry_id}_{self.endpoint_id}_{self.device_name}",
                )
            },
            manufacturer=DEFAULT_NAME,
            configuration_url=URL(
                f"{coordinator.config_entry.data[CONF_URL]}#!/{self.endpoint_id}/docker/containers/{self.device_id}"
            ),
            model="Container",
            name=self.device_name,
            # If the container belongs to a stack, nest it under the stack
            # else it's the endpoint
            via_device_id=dr.async_get_device_id_by_identifier(
                coordinator.hass,
                (
                    DOMAIN,
                    f"{coordinator.config_entry.entry_id}_{self.endpoint_id}_stack_{device_info.stack.id}"
                    if device_info.stack
                    else f"{coordinator.config_entry.entry_id}_{self.endpoint_id}",
                ),
                config_entry_id=coordinator.config_entry.entry_id,
            ),
            translation_key=None if self.device_name else "unknown_container",
            entry_type=DeviceEntryType.SERVICE,
        )
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}"
            f"_{self.endpoint_id}_{self.device_name}_{entity_description.key}"
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the device is available."""
        return (
            super().available
            and self.endpoint_id in self.coordinator.data
            and self.device_name in self.coordinator.data[self.endpoint_id].containers
        )

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Remove the entity when its container is gone.

        The coordinator forgets a departed container, so a container that comes
        back under the same name is added again with its fresh (ephemeral)
        container ID. Only the entity object is removed; the entity registry
        entry stays, so the entity keeps its entity ID and history.
        """
        if (
            self.endpoint_id,
            self.device_name,
        ) not in self.coordinator.known_containers:
            self.hass.async_create_task(self.async_remove())
            return
        super()._handle_coordinator_update()

    @property
    def container_data(self) -> PortainerContainerData:
        """Return the coordinator data for this container."""
        return self.coordinator.data[self.endpoint_id].containers[self.device_name]


class PortainerStackEntity(PortainerCoordinatorEntity):
    """Base implementation for Portainer stack."""

    def __init__(
        self,
        coordinator: PortainerCoordinator,
        entity_description: EntityDescription,
        device_info: PortainerStackData,
        via_device: PortainerCoordinatorData,
    ) -> None:
        """Initialize a Portainer stack."""
        super().__init__(coordinator)
        self.entity_description = entity_description
        self._device_info = device_info
        self.stack_id = device_info.stack.id
        self.device_name = device_info.stack.name
        self.endpoint_id = via_device.endpoint.id
        self.endpoint_name = via_device.endpoint.name

        self._attr_device_info = DeviceInfo(
            identifiers={
                (
                    DOMAIN,
                    f"{coordinator.config_entry.entry_id}_{self.endpoint_id}_stack_{self.stack_id}",
                )
            },
            manufacturer=DEFAULT_NAME,
            configuration_url=URL(
                f"{coordinator.config_entry.data[CONF_URL]}#!/{self.endpoint_id}/docker/stacks/{self.device_name}"
            ),
            model="Stack",
            name=self.device_name,
            via_device_id=dr.async_get_device_id_by_identifier(
                coordinator.hass,
                (DOMAIN, f"{coordinator.config_entry.entry_id}_{self.endpoint_id}"),
                config_entry_id=coordinator.config_entry.entry_id,
            ),
        )
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}"
            f"_{self.stack_id}_{entity_description.key}"
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the stack is available."""
        return (
            super().available
            and self.endpoint_id in self.coordinator.data
            and self.device_name in self.coordinator.data[self.endpoint_id].stacks
        )

    @property
    def stack_data(self) -> PortainerStackData:
        """Return the coordinator data for this stack."""
        return self.coordinator.data[self.endpoint_id].stacks[self.device_name]


class PortainerDockerSystemDiskSpaceEndpointEntity(
    PortainerDockerDiskSpaceCoordinatorEntity
):
    """Base class for endpoint entities.

    Backed by the docker system disk space coordinator.
    """

    def __init__(
        self,
        coordinator: PortainerDockerDiskSpaceCoordinator,
        entity_description: EntityDescription,
        device_info: PortainerCoordinatorData,
    ) -> None:
        """Initialize a Portainer docker system disk space endpoint entity."""
        super().__init__(coordinator)
        self.entity_description = entity_description
        self.endpoint_id = device_info.endpoint.id
        self._device_info = device_info
        self._attr_device_info = DeviceInfo(
            identifiers={
                (DOMAIN, f"{coordinator.config_entry.entry_id}_{self.endpoint_id}")
            },
            configuration_url=URL(
                f"{coordinator.config_entry.data[CONF_URL]}#!/{self.endpoint_id}/docker/dashboard"
            ),
            manufacturer=DEFAULT_NAME,
            model="Endpoint",
            name=device_info.endpoint.name,
        )
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}"
            f"_{device_info.endpoint.id}"
            f"_{entity_description.key}"
        )


def _volume_device_info(
    coordinator: PortainerCoordinator | PortainerDockerDiskSpaceCoordinator,
    endpoint_id: int,
    volume_name: str,
) -> DeviceInfo:
    """Return the device info of a volume."""
    entry = coordinator.config_entry
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}_{endpoint_id}_volume_{volume_name}")},
        manufacturer=DEFAULT_NAME,
        configuration_url=URL(
            f"{entry.data[CONF_URL]}#!/{endpoint_id}/docker/volumes/{volume_name}"
        ),
        model="Volume",
        name=volume_name,
        via_device_id=dr.async_get_device_id_by_identifier(
            coordinator.hass,
            (DOMAIN, f"{entry.entry_id}_{endpoint_id}"),
            config_entry_id=entry.entry_id,
        ),
    )


class PortainerVolumeEntity(PortainerCoordinatorEntity):
    """Base implementation for Portainer volume."""

    def __init__(
        self,
        coordinator: PortainerCoordinator,
        entity_description: EntityDescription,
        device_info: DockerVolume,
        via_device: PortainerCoordinatorData,
    ) -> None:
        """Initialize a Portainer volume."""
        super().__init__(coordinator)
        self.entity_description = entity_description
        self._device_info = device_info
        self.volume_name = device_info.name
        self.endpoint_id = via_device.endpoint.id
        self.endpoint_name = via_device.endpoint.name
        self._attr_device_info = _volume_device_info(
            coordinator, self.endpoint_id, self.volume_name
        )
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}"
            f"_{self.endpoint_id}_volume"
            f"_{self.volume_name}_{entity_description.key}"
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the volume is available."""
        return (
            super().available
            and self.endpoint_id in self.coordinator.data
            and self.volume_name in self.coordinator.data[self.endpoint_id].volumes
        )

    @property
    def volume_data(self) -> PortainerVolumeData:
        """Return the coordinator data for this volume."""
        return self.coordinator.data[self.endpoint_id].volumes[self.volume_name]


class PortainerDockerDiskSpaceVolumeEntity(PortainerDockerDiskSpaceCoordinatorEntity):
    """Base class for volume entities backed by the Docker disk space coordinator."""

    def __init__(
        self,
        coordinator: PortainerDockerDiskSpaceCoordinator,
        entity_description: EntityDescription,
        device_info: DockerVolume,
        via_device: PortainerCoordinatorData,
    ) -> None:
        """Initialize a Portainer volume disk space entity."""
        super().__init__(coordinator)
        self.entity_description = entity_description
        self.volume_name = device_info.name
        self.endpoint_id = via_device.endpoint.id
        self._attr_device_info = _volume_device_info(
            coordinator, self.endpoint_id, self.volume_name
        )
        self._attr_unique_id = (
            f"{coordinator.config_entry.entry_id}"
            f"_{self.endpoint_id}_volume"
            f"_{self.volume_name}_{entity_description.key}"
        )

    @override
    async def async_added_to_hass(self) -> None:
        """Also follow the main coordinator, which notices deleted volumes."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.config_entry.runtime_data.async_add_listener(
                self._handle_coordinator_update
            )
        )

    @property
    @override
    def available(self) -> bool:
        """Return if the volume still exists and its endpoint has disk space data."""
        data = self.coordinator.config_entry.runtime_data.data
        return (
            super().available
            and self.endpoint_id in data
            and self.volume_name in data[self.endpoint_id].volumes
        )

    @property
    def volume_usage(self) -> dict[str, Any] | None:
        """Return the disk usage item for this volume.

        Docker only measures volumes of the local driver without mount options.
        """
        return self.coordinator.data[self.endpoint_id].volumes.get(self.volume_name)
