"""Support for Portainer buttons."""

from abc import abstractmethod
import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING, Any, override

from pyportainer import (
    DockerContainerState,
    Portainer,
    PortainerAuthenticationError,
    PortainerConnectionError,
    PortainerError,
    PortainerTimeoutError,
)
from pyportainer.models.docker import DockerContainer
from pyportainer.models.stacks import Stack, StackType
from yarl import URL

from homeassistant.components.button import (
    ButtonDeviceClass,
    ButtonEntity,
    ButtonEntityDescription,
)
from homeassistant.const import CONF_URL, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import PortainerConfigEntry
from .const import DEFAULT_NAME, DOMAIN
from .coordinator import (
    PortainerContainerData,
    PortainerCoordinator,
    PortainerCoordinatorData,
    PortainerStackData,
)
from .entity import (
    PortainerContainerEntity,
    PortainerCoordinatorEntity,
    PortainerEndpointEntity,
    PortainerStackEntity,
)
from .util import async_add_entities_by_subentry, is_portainer_container

PARALLEL_UPDATES = 1
# Library streams have no total timeout
PULL_IMAGE_TIMEOUT = timedelta(minutes=10)


async def _async_pull_image(
    portainer: Portainer, endpoint_id: int, container: PortainerContainerData
) -> None:
    """Pull the newest version of the container's image without recreating it."""
    config = container.container_inspect.config
    if TYPE_CHECKING:
        assert config is not None
        assert config.image is not None
    image = config.image
    try:
        async with asyncio.timeout(PULL_IMAGE_TIMEOUT.total_seconds()):
            async for _ in portainer.image_pull(endpoint_id, image):
                pass
    except TimeoutError as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="image_pull_timeout",
        ) from err
    except (
        PortainerAuthenticationError,
        PortainerConnectionError,
        PortainerTimeoutError,
    ):
        raise
    except PortainerError as err:
        # Portainer only adds stored registry credentials to its own pulls
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="image_pull_failed",
            translation_placeholders={"image": image},
        ) from err


async def _async_recreate_container(
    portainer: Portainer, endpoint_id: int, container: PortainerContainerData
) -> DockerContainer:
    """Recreate the container with a freshly pulled image."""
    # The button stays when Portainer replaces the container under the same name
    if is_portainer_container(container):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="recreate_portainer_container",
        )
    return await portainer.container_recreate(
        endpoint_id=endpoint_id,
        container_id=container.container.id,
        timeout=timedelta(minutes=10),
        pull_image=True,
    )


@dataclass(frozen=True, kw_only=True)
class PortainerEndpointButtonDescription(ButtonEntityDescription):
    """Class to describe a Portainer endpoint button entity."""

    press_action: Callable[[Portainer, int], Coroutine[Any, Any, Any]]


@dataclass(frozen=True, kw_only=True)
class PortainerContainerButtonDescription(ButtonEntityDescription):
    """Class to describe a Portainer container button entity."""

    press_action: Callable[
        [Portainer, int, PortainerContainerData],
        Coroutine[Any, Any, DockerContainer | None],
    ]
    available_fn: Callable[[PortainerContainerData], bool]
    supported_fn: Callable[[PortainerContainerData], bool] = lambda _: True


@dataclass(frozen=True, kw_only=True)
class PortainerStackButtonDescription(ButtonEntityDescription):
    """Class to describe a Portainer stack button entity."""

    press_action: Callable[[Portainer, int, int], Coroutine[Any, Any, Stack]]


CHECK_IMAGE_UPDATES_BUTTON = ButtonEntityDescription(
    key="check_image_updates",
    translation_key="check_image_updates",
    entity_category=EntityCategory.CONFIG,
)

ENDPOINT_BUTTONS: tuple[PortainerEndpointButtonDescription, ...] = (
    PortainerEndpointButtonDescription(
        key="images_prune",
        translation_key="images_prune",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        press_action=(
            lambda portainer, endpoint_id: portainer.images_prune(
                endpoint_id=endpoint_id, dangling=False, until=timedelta(days=0)
            )
        ),
    ),
    PortainerEndpointButtonDescription(
        key="volumes_prune",
        translation_key="volumes_prune",
        entity_category=EntityCategory.CONFIG,
        press_action=(
            lambda portainer, endpoint_id: portainer.prune_volumes(endpoint_id)
        ),
    ),
    PortainerEndpointButtonDescription(
        key="build_cache_prune",
        translation_key="build_cache_prune",
        entity_category=EntityCategory.CONFIG,
        press_action=(
            lambda portainer, endpoint_id: portainer.prune_build_cache(
                endpoint_id, all_cache=True
            )
        ),
    ),
    PortainerEndpointButtonDescription(
        key="networks_prune",
        translation_key="networks_prune",
        entity_category=EntityCategory.CONFIG,
        press_action=(
            lambda portainer, endpoint_id: portainer.prune_networks(endpoint_id)
        ),
    ),
)

CONTAINER_BUTTONS: tuple[PortainerContainerButtonDescription, ...] = (
    PortainerContainerButtonDescription(
        key="restart",
        translation_key="restart_container",
        device_class=ButtonDeviceClass.RESTART,
        entity_category=EntityCategory.CONFIG,
        press_action=(
            lambda portainer, endpoint_id, container: portainer.restart_container(
                endpoint_id, container.container.id
            )
        ),
        available_fn=lambda container: (
            container.container.state != DockerContainerState.PAUSED
        ),
    ),
    PortainerContainerButtonDescription(
        key="pause",
        translation_key="pause_container",
        entity_category=EntityCategory.CONFIG,
        press_action=(
            lambda portainer, endpoint_id, container: portainer.pause_container(
                endpoint_id, container.container.id
            )
        ),
        available_fn=lambda container: (
            container.container.state == DockerContainerState.RUNNING
        ),
    ),
    PortainerContainerButtonDescription(
        key="resume",
        translation_key="resume_container",
        entity_category=EntityCategory.CONFIG,
        press_action=(
            lambda portainer, endpoint_id, container: portainer.unpause_container(
                endpoint_id, container.container.id
            )
        ),
        available_fn=lambda container: (
            container.container.state == DockerContainerState.PAUSED
        ),
    ),
    PortainerContainerButtonDescription(
        key="recreate",
        translation_key="recreate_container",
        entity_category=EntityCategory.CONFIG,
        press_action=_async_recreate_container,
        available_fn=lambda container: (
            container.container.state
            not in (DockerContainerState.REMOVING, DockerContainerState.DEAD)
        ),
        supported_fn=lambda container: not is_portainer_container(container),
    ),
    PortainerContainerButtonDescription(
        key="pull_image",
        translation_key="pull_image",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        press_action=_async_pull_image,
        available_fn=lambda container: bool(
            container.container_inspect.config
            and container.container_inspect.config.image
        ),
    ),
    PortainerContainerButtonDescription(
        key="kill",
        translation_key="kill_container",
        entity_category=EntityCategory.CONFIG,
        press_action=(
            lambda portainer, endpoint_id, container: portainer.kill_container(
                endpoint_id, container.container.id
            )
        ),
        available_fn=lambda container: (
            container.container.state
            in (DockerContainerState.RUNNING, DockerContainerState.PAUSED)
        ),
    ),
)

STACK_BUTTONS: tuple[PortainerStackButtonDescription, ...] = (
    PortainerStackButtonDescription(
        key="update_stack",
        translation_key="update_stack",
        device_class=ButtonDeviceClass.UPDATE,
        entity_category=EntityCategory.CONFIG,
        press_action=(
            lambda portainer, endpoint_id, stack_id: portainer.update_stack(
                endpoint_id, stack_id, timeout=timedelta(minutes=10)
            )
        ),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PortainerConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Portainer buttons."""
    coordinator = entry.runtime_data
    async_add_entities(
        [PortainerCheckImageUpdatesButton(coordinator, CHECK_IMAGE_UPDATES_BUTTON)]
    )

    def _async_add_new_endpoints(endpoints: list[PortainerCoordinatorData]) -> None:
        """Add new endpoint binary sensors."""
        async_add_entities_by_subentry(
            async_add_entities,
            coordinator.subentry_id_for_endpoint,
            (
                (
                    PortainerEndpointButton(
                        coordinator,
                        entity_description,
                        endpoint,
                    ),
                    endpoint.id,
                )
                for entity_description in ENDPOINT_BUTTONS
                for endpoint in endpoints
            ),
        )

    def _async_add_new_containers(
        containers: list[tuple[PortainerCoordinatorData, PortainerContainerData]],
    ) -> None:
        """Add new container button sensors."""
        async_add_entities_by_subentry(
            async_add_entities,
            coordinator.subentry_id_for_endpoint,
            (
                (
                    PortainerContainerButton(
                        coordinator,
                        entity_description,
                        container,
                        endpoint,
                    ),
                    endpoint.id,
                )
                for (endpoint, container) in containers
                for entity_description in CONTAINER_BUTTONS
                if entity_description.supported_fn(container)
            ),
        )

    def _async_add_new_stacks(
        stacks: list[tuple[PortainerCoordinatorData, PortainerStackData]],
    ) -> None:
        """Add new stack buttons."""
        async_add_entities_by_subentry(
            async_add_entities,
            coordinator.subentry_id_for_endpoint,
            (
                (
                    PortainerStackButton(
                        coordinator,
                        entity_description,
                        stack,
                        endpoint,
                    ),
                    endpoint.id,
                )
                for (endpoint, stack) in stacks
                # Portainer updates Kubernetes stacks through a different API
                if stack.stack.stack_type != StackType.KUBERNETES
                for entity_description in STACK_BUTTONS
            ),
        )

    coordinator.new_endpoints_callbacks.append(_async_add_new_endpoints)
    coordinator.new_containers_callbacks.append(_async_add_new_containers)
    coordinator.new_stacks_callbacks.append(_async_add_new_stacks)

    _async_add_new_endpoints(
        [
            endpoint
            for endpoint in coordinator.data.values()
            if endpoint.id in coordinator.known_endpoints
        ]
    )
    _async_add_new_containers(
        [
            (endpoint, container)
            for endpoint in coordinator.data.values()
            for container in endpoint.containers.values()
        ]
    )
    _async_add_new_stacks(
        [
            (endpoint, stack)
            for endpoint in coordinator.data.values()
            for stack in endpoint.stacks.values()
        ]
    )


class PortainerBaseButton(ButtonEntity):
    """Common base for Portainer buttons.

    Ensures the async_press logic isn't duplicated.
    """

    coordinator: PortainerCoordinator

    @abstractmethod
    async def _async_press_call(self) -> None:
        """Abstract method used per Portainer button class."""

    @override
    async def async_press(self) -> None:
        """Trigger the Portainer button press service."""
        await self.coordinator.async_call_portainer(self._async_press_call())
        await self.coordinator.async_request_refresh()


class PortainerCheckImageUpdatesButton(PortainerCoordinatorEntity, PortainerBaseButton):
    """Defines the button that checks all containers for image updates now."""

    def __init__(
        self,
        coordinator: PortainerCoordinator,
        entity_description: ButtonEntityDescription,
    ) -> None:
        """Initialize the check for image updates button."""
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

    @override
    async def _async_press_call(self) -> None:
        """Check all containers for image updates."""
        if TYPE_CHECKING:
            assert self.coordinator.watcher is not None
        await self.coordinator.watcher.check_now()


class PortainerEndpointButton(PortainerEndpointEntity, PortainerBaseButton):
    """Defines a Portainer endpoint button."""

    entity_description: PortainerEndpointButtonDescription

    @override
    async def _async_press_call(self) -> None:
        """Call the endpoint button press action."""
        await self.entity_description.press_action(
            self.coordinator.portainer, self.device_id
        )


class PortainerContainerButton(PortainerContainerEntity, PortainerBaseButton):
    """Defines a Portainer button."""

    entity_description: PortainerContainerButtonDescription

    @property
    @override
    def available(self) -> bool:
        """Return if the button is available."""
        return super().available and self.entity_description.available_fn(
            self.container_data
        )

    @override
    async def _async_press_call(self) -> None:
        """Call the container button press action."""
        await self.entity_description.press_action(
            self.coordinator.portainer,
            self.endpoint_id,
            self.container_data,
        )


class PortainerStackButton(PortainerStackEntity, PortainerBaseButton):
    """Defines a Portainer stack button."""

    entity_description: PortainerStackButtonDescription

    @override
    async def _async_press_call(self) -> None:
        """Call the stack button press action."""
        await self.entity_description.press_action(
            self.coordinator.portainer, self.endpoint_id, self.stack_id
        )
